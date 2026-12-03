"""Phase 4's checks for one email: its attachments' contents, its links' destinations, and what reputation services know.

Everything found here can only add suspicion. A clean answer, a missing record or a
failed lookup never lowers it.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ..analysis import domains, links
from ..analysis.document import Document, Link
from ..analysis.engine import Findings
from ..domain.enums import IndicatorType, Reputation, ScanStatus, Severity
from ..domain.messages import AttachmentInfo, Evidence, ReputationResult, ScanResult
from ..providers.http import ProviderError
from . import files
from .reputation import Reputations, link_for_lookup
from .scanners import ClamAV, Yara
from .shortlinks import ShortLinks

REPUTATION, MALWARE = "reputation", "malware"
MAX_ATTACHMENTS = 10
MAX_HOSTS = 6
MAX_SHORT = 3
_SEVERITY = {"high": Severity.HIGH, "medium": Severity.MEDIUM, "low": Severity.LOW}


@dataclass
class AttachmentCheck:
    reference: str
    filename: str
    status: ScanStatus
    sha256: str | None = None
    mime: str | None = None
    scanners: dict[str, str] = field(default_factory=dict)
    codes: list[str] = field(default_factory=list)


@dataclass
class Enrichment:
    evidence: list[Evidence] = field(default_factory=list)
    attachments: list[AttachmentCheck] = field(default_factory=list)
    # Per link address as written in the email: (reputation, threat status, where a short link goes)
    links: dict[str, tuple[Reputation, ScanStatus, dict | None]] = field(default_factory=dict)
    lookups: list[ReputationResult] = field(default_factory=list)

    @property
    def unchecked(self) -> bool:
        """An attachment that couldn't be read or scanned at all."""
        return any(item.status is ScanStatus.ERROR for item in self.attachments)


def _found(source: str, code: str, detail: str, severity: Severity) -> Evidence:
    return Evidence(source=source, code=code, detail=detail[:300], severity=severity)


@dataclass
class Intel:
    reputations: Reputations | None = None
    clamav: ClamAV | None = None
    yara: Yara | None = None
    short_links: ShortLinks | None = None
    max_attachment_bytes: int = 25 * 1024 * 1024

    def enrich(self, findings: Findings, download: Callable[[AttachmentInfo], bytes] | None, *, lookups: bool, expand: bool) -> Enrichment:
        out = Enrichment()
        hashes = self._attachments(findings, download, out)
        targets = self._links(findings, out, expand)
        if not lookups or self.reputations is None or not self.reputations.configured:
            out.evidence.append(_found(REPUTATION, "lookups_off", "No reputation service was asked." if self.reputations is None or not self.reputations.configured else "Reputation lookups are turned off in your privacy settings.", Severity.INFO))
            return out
        self._reputation(findings, out, hashes, targets)
        return out

    # ---------- attachments ----------
    def _attachments(self, findings: Findings, download, out: Enrichment) -> list[tuple[str, str]]:
        hashes = []
        for item in findings.email.attachments[:MAX_ATTACHMENTS]:
            check = AttachmentCheck(item.provider_attachment_id, item.filename, ScanStatus.PENDING)
            out.attachments.append(check)
            shown = files.re.sub(r"[^\w .()+-]", "?", item.filename)[:80]
            if download is None:
                check.status = ScanStatus.UNSUPPORTED
                continue
            if item.size > self.max_attachment_bytes:
                check.status = ScanStatus.UNSUPPORTED
                out.evidence.append(_found(MALWARE, "too_large_to_scan", f"“{shown}” is too large to scan here. Open it only if you expected it.", Severity.LOW))
                continue
            try:
                data = download(item)
            except (ProviderError, ValueError) as error:
                check.status = ScanStatus.ERROR
                out.evidence.append(_found(MALWARE, "attachment_unchecked", f"“{shown}” couldn't be read for scanning ({str(error)[:80]}). Don't open it until it is checked.", Severity.INFO))
                continue
            report = files.inspect(item.filename, data)
            check.sha256, check.mime, check.codes = report.sha256, report.mime, [entry.code for entry in report.evidence]
            out.evidence += report.evidence
            hashes.append((report.sha256, shown))
            if report.links:
                page = Document(links=[Link(url, "", "anchor") for url in report.links[:50]])
                _, inside = links.examine(page, sender_domain=findings.auth.from_domain, bulk=False, authenticated=findings.auth.aligned)
                out.evidence += [entry.model_copy(update={"detail": f"In “{shown}”: {entry.detail}"[:300]}) for entry in inside]
            results: list[ScanResult] = []
            if self.clamav is not None:
                results.append(self.clamav.scan(data))
            if self.yara is not None:
                result, matches = self.yara.scan(data)
                # Inside a zip too: an Office document's parts are compressed.
                for _, content in files.members(data) if report.kind == "zip" else []:
                    inner, inner_matches = self.yara.scan(content)
                    matches += [match for match in inner_matches if match not in matches]
                    if inner.status is ScanStatus.ERROR:
                        result = inner
                if matches and result.status is not ScanStatus.ERROR:
                    result = ScanResult(scanner="yara", status=ScanStatus.MALICIOUS if any(level == "high" for _, level in matches) else ScanStatus.SUSPICIOUS, detail=", ".join(rule for rule, _ in matches)[:300])
                results.append(result)
                for rule, level in matches:
                    out.evidence.append(_found(MALWARE, "rule_match", f"“{shown}” matches the rule {rule}.", _SEVERITY.get(level, Severity.MEDIUM)))
            for result in results:
                check.scanners[result.scanner] = f"{result.status.value}: {result.detail}"[:200]
                if result.scanner == "clamav" and result.status is ScanStatus.MALICIOUS:
                    out.evidence.append(_found(MALWARE, "malware_found", f"ClamAV found {result.detail} in “{shown}”.", Severity.HIGH))
            statuses = {result.status for result in results}
            static_high = any(entry.severity is Severity.HIGH for entry in report.evidence)
            if ScanStatus.MALICIOUS in statuses:
                check.status = ScanStatus.MALICIOUS
            elif static_high or ScanStatus.SUSPICIOUS in statuses or report.evidence:
                check.status = ScanStatus.SUSPICIOUS
            elif ScanStatus.ERROR in statuses:
                check.status = ScanStatus.ERROR
                out.evidence.append(_found(MALWARE, "attachment_unchecked", f"“{shown}” couldn't be scanned for malware. Don't open it until it is checked.", Severity.INFO))
            elif any(result.scanner == "clamav" and result.status is ScanStatus.CLEAN for result in results):
                check.status = ScanStatus.CLEAN
            else:
                # Nothing found, but no malware scanner looked.
                check.status = ScanStatus.UNVERIFIED
        return hashes

    # ---------- links ----------
    def _links(self, findings: Findings, out: Enrichment, expand: bool) -> dict[str, str]:
        """Lookup address per link written in the email, after following short links."""
        targets, expanded = {}, 0
        for item in findings.links:
            if item.scheme not in {"http", "https"} or item.link.url in targets:
                continue
            where = None
            if expand and self.short_links is not None and item.domain in domains.SHORTENERS and expanded < MAX_SHORT:
                expanded += 1
                where = self.short_links.expand(item.link.url)
                final = where.get("final_url")
                if final:
                    seen = links.parse(Link(str(final), "", "anchor"))
                    if seen is not None:
                        _, behind = links.examine(Document(links=[Link(str(final), "", "anchor")]), sender_domain=findings.auth.from_domain, bulk=findings.bulk, authenticated=findings.auth.aligned)
                        out.evidence += [entry.model_copy(update={"detail": f"Behind a short link: {entry.detail}"[:300]}) for entry in behind]
                        if len(where["hops"]) > 2:
                            out.evidence.append(_found(links.SOURCE, "redirect_chain", f"A short link passes through {len(where['hops'])} addresses before {seen.host}.", Severity.LOW))
            out.links[item.link.url] = (Reputation.UNKNOWN, ScanStatus.PENDING, where)
            targets[item.link.url] = link_for_lookup(str(where["final_url"]) if where and where.get("final_url") else item.link.url)
        return targets

    # ---------- reputation ----------
    def _reputation(self, findings: Findings, out: Enrichment, hashes: list[tuple[str, str]], targets: dict[str, str]) -> None:
        ask = self.reputations

        def take(results: list[ReputationResult], about: str, *, sender: bool = False, address: bool = False) -> Reputation | None:
            """The worst answer; None when no service could be asked about it."""
            out.lookups += results
            if not results:
                return None
            worst = Reputation.UNKNOWN
            for found in results:
                if found.reputation is Reputation.ERROR:
                    out.evidence.append(_found(REPUTATION, "lookup_failed", f"{found.source} couldn't be asked about {about}: {found.error}", Severity.INFO))
                elif found.reputation is Reputation.MALICIOUS:
                    worst = Reputation.MALICIOUS
                    # A shared mail server's reputation says little about this one message.
                    out.evidence.append(_found(REPUTATION, "bad_reputation", f"{found.source} lists {about} as malicious.", Severity.MEDIUM if address else Severity.HIGH))
                elif found.reputation is Reputation.SUSPICIOUS and worst is not Reputation.MALICIOUS:
                    worst = Reputation.SUSPICIOUS
                    out.evidence.append(_found(REPUTATION, "doubtful_reputation", f"{found.source} reports {about} as suspicious.", Severity.LOW if address else Severity.MEDIUM))
            return worst

        for sha256, shown in hashes:
            verdict = take(ask.lookup(IndicatorType.FILE_SHA256, sha256), f"the attachment “{shown}”")
            for check in out.attachments:
                if check.sha256 == sha256 and verdict is Reputation.MALICIOUS:
                    check.status = ScanStatus.MALICIOUS
        sender = domains.registrable(findings.auth.from_domain)
        if sender and sender not in domains.FREEMAIL and not domains.is_protected(sender):
            take(ask.lookup(IndicatorType.SENDER_DOMAIN, sender), f"the sender domain {sender}", sender=True)
        if findings.auth.sending_ip:
            take(ask.lookup(IndicatorType.INFRASTRUCTURE_IP, findings.auth.sending_ip), f"the sending server {findings.auth.sending_ip}", address=True)
        # One link per host, and well-known companies' own sites aren't asked about.
        chosen: dict[str, str] = {}
        for original, target in targets.items():
            host = links.parse(Link(target, "", "anchor"))
            if host is None or not host.host or domains.is_protected(host.domain) or host.domain in chosen:
                continue
            if len(chosen) >= MAX_HOSTS:
                break
            chosen[host.domain] = original
        for domain, original in chosen.items():
            verdict = take(ask.lookup(IndicatorType.URL, targets[original]) + ask.lookup(IndicatorType.URL_HOSTNAME, domain), f"a link to {domain}")
            for url, (_, _, where) in list(out.links.items()):
                parsed = links.parse(Link(targets.get(url, url), "", "anchor"))
                if parsed is not None and parsed.domain == domain and verdict is not None:
                    status = ScanStatus.MALICIOUS if verdict is Reputation.MALICIOUS else ScanStatus.SUSPICIOUS if verdict is Reputation.SUSPICIOUS else ScanStatus.UNVERIFIED
                    out.links[url] = (verdict, status, where)

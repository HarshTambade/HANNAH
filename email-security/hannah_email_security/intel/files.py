"""What a file really is and what it carries, read from its bytes. Nothing is opened, run or written to disk."""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
import zlib
from dataclasses import dataclass, field

from ..domain.enums import Severity
from ..domain.messages import Evidence

# Kept apart from the checks of attachment names, so that names and contents count as two kinds of check.
SOURCE = "files"
MAX_ENTRIES = 2000
MAX_INFLATE = 8 * 1024 * 1024
# Streams of a PDF that are tried for compressed names. Real documents seldom have more.
MAX_STREAMS = 5000
_RUNNABLE = re.compile(r"\.(?:exe|scr|com|pif|bat|cmd|msi|ps1|vbs|vbe|js|jse|wsf|wsh|hta|cpl|jar|lnk|reg|iso|img|vhdx?|chm|dll|sys|elf|apk|app|sh|xll|msix|appx|url|scf|inf)$", re.IGNORECASE)
_ARCHIVE_NAME = re.compile(r"\.(?:zip|rar|7z|gz|tar|bz2|xz|cab|iso|img)$", re.IGNORECASE)
_DOCUMENT_NAME = re.compile(r"\.(?:pdf|docx?|xlsx?|pptx?|rtf|txt|csv|jpe?g|png|gif|odt|ods)$", re.IGNORECASE)
_PDF_ACTIONS = {b"/JavaScript": ("pdf_script", Severity.MEDIUM, "runs script code when opened"), b"/JS": ("pdf_script", Severity.MEDIUM, "runs script code when opened"),
                b"/Launch": ("pdf_launch", Severity.HIGH, "can start a program"), b"/EmbeddedFile": ("pdf_embedded_file", Severity.LOW, "carries another file inside"),
                b"/SubmitForm": ("pdf_submits_form", Severity.MEDIUM, "sends what is typed into it somewhere")}
_URI = re.compile(rb"/URI\s*\(([^)]{4,2000})\)")


@dataclass
class FileReport:
    sha256: str
    size: int
    kind: str  # what the bytes are, such as "pdf", "zip", "program"
    mime: str
    evidence: list[Evidence] = field(default_factory=list)
    links: list[str] = field(default_factory=list)


def sniff(data: bytes) -> tuple[str, str]:
    head = data[:4096]
    if head.startswith(b"MZ"):
        return "program", "application/x-msdownload"
    if head.startswith((b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")):
        return "program", "application/x-executable"
    if head.startswith(b"L\x00\x00\x00\x01\x14\x02\x00"):
        return "shortcut", "application/x-ms-shortcut"
    if head.startswith(b"#!"):
        return "script", "text/x-script"
    if head.startswith(b"%PDF") or b"%PDF-" in head[:1024]:
        return "pdf", "application/pdf"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip", "application/zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole", "application/x-ole-storage"
    if head.startswith(b"{\\rt"):
        return "rtf", "application/rtf"
    if head.startswith((b"Rar!\x1a\x07", b"7z\xbc\xaf\x27\x1c", b"\x1f\x8b", b"MSCF")):
        return "archive", "application/octet-stream"
    if len(data) > 0x8006 and data[0x8001:0x8006] == b"CD001":
        return "disk_image", "application/x-iso9660-image"
    if head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"RIFF")):
        return "image", "image/*"
    lowered = head.lower().lstrip()
    if lowered.startswith((b"<!doctype html", b"<html", b"<svg", b"<?xml")) or b"<script" in lowered or b"<form" in lowered:
        return "page", "text/html"
    return "other", "application/octet-stream"


def members(data: bytes, *, limit: int = 20) -> list[tuple[str, bytes]]:
    """A zip's files, unpacked within limits, for scanners that read raw bytes (Office documents are zips)."""
    found, budget = [], MAX_INFLATE
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for entry in archive.infolist()[:MAX_ENTRIES]:
                if len(found) >= limit or budget <= 0:
                    break
                if entry.is_dir() or entry.flag_bits & 0x1 or entry.file_size > budget:
                    continue
                with archive.open(entry) as part:
                    content = part.read(budget)
                budget -= len(content)
                found.append((entry.filename, content))
    except (zipfile.BadZipFile, zlib.error, ValueError, OSError, EOFError, RuntimeError, NotImplementedError):
        pass
    return found


def _found(code: str, detail: str, severity: Severity) -> Evidence:
    return Evidence(source=SOURCE, code=code, detail=detail[:300], severity=severity)


def inspect(name: str, data: bytes) -> FileReport:
    kind, mime = sniff(data)
    report = FileReport(hashlib.sha256(data).hexdigest(), len(data), kind, mime)
    shown = re.sub(r"[^\w .()+-]", "?", name)[:80]
    if kind in {"program", "shortcut", "disk_image"} and _DOCUMENT_NAME.search(name.strip()):
        report.evidence.append(_found("disguised_program", f"“{shown}” is named like a document but is a {kind.replace('_', ' ')}.", Severity.HIGH))
    elif kind in {"program", "shortcut", "script", "disk_image"}:
        report.evidence.append(_found("file_is_program", f"“{shown}” is a {kind.replace('_', ' ')}.", Severity.HIGH))
    try:
        if kind == "zip":
            _zip(report, shown, data)
        elif kind == "pdf":
            _pdf(report, shown, data)
        elif kind == "ole" and (b"_\x00V\x00B\x00A\x00_\x00P\x00R\x00O\x00J\x00E\x00C\x00T" in data or b"V\x00B\x00A\x00" in data):
            report.evidence.append(_found("file_macros", f"“{shown}” contains macros.", Severity.MEDIUM))
        elif kind == "rtf" and re.search(rb"\\objdata|\\objupdate|\\objautlink", data[:MAX_INFLATE]):
            report.evidence.append(_found("rtf_object", f"“{shown}” contains an embedded object that can update itself.", Severity.MEDIUM))
        elif kind == "page" and re.search(rb"type\s*=\s*[\"']?password", data[:MAX_INFLATE], re.IGNORECASE):
            report.evidence.append(_found("page_asks_password", f"“{shown}” is a page that asks for a password.", Severity.HIGH))
    except (zipfile.BadZipFile, zlib.error, ValueError, OSError, EOFError, RuntimeError, NotImplementedError):
        report.evidence.append(_found("damaged_file", f"“{shown}” is damaged or built to confuse readers.", Severity.LOW))
    return report


def _zip(report: FileReport, shown: str, data: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries[:MAX_ENTRIES]]
        office = "[Content_Types].xml" in names
        if office:
            if any(name.lower().endswith("vbaproject.bin") for name in names):
                hidden = not re.search(r"m$", shown.rsplit(".", 1)[-1].lower())
                report.evidence.append(_found("hidden_macros" if hidden else "file_macros", f"“{shown}” contains macros{' although its name says it has none' if hidden else ''}.", Severity.HIGH if hidden else Severity.MEDIUM))
            read = 0
            for entry in entries:
                if entry.filename.endswith(".rels") and read < MAX_INFLATE and entry.file_size < MAX_INFLATE:
                    with archive.open(entry) as part:
                        text = part.read(MAX_INFLATE - read)
                    read += len(text)
                    if re.search(rb"TargetMode=\"External\"[^>]*?(?:attachedTemplate|oleObject|frame|subDocument)|(?:attachedTemplate|oleObject|frame|subDocument)[^>]*?TargetMode=\"External\"", text):
                        report.evidence.append(_found("remote_template", f"“{shown}” loads a template or object from the internet when opened.", Severity.HIGH))
                        break
            return
        if len(entries) > MAX_ENTRIES:
            report.evidence.append(_found("huge_archive", f"“{shown}” holds more than {MAX_ENTRIES} files.", Severity.MEDIUM))
        unpacked = sum(entry.file_size for entry in entries)
        if unpacked > 1_000_000_000 or (unpacked > 100_000_000 and unpacked > 100 * max(1, len(data))):
            report.evidence.append(_found("archive_bomb", f"“{shown}” unpacks to {unpacked // 1_000_000} MB, built to overwhelm scanners.", Severity.MEDIUM))
        if any(entry.flag_bits & 0x1 for entry in entries):
            report.evidence.append(_found("encrypted_archive", f"“{shown}” is locked with a password, so its contents can't be scanned.", Severity.MEDIUM))
        if any(name.startswith(("/", "\\")) or ".." in re.split(r"[\\/]", name) or re.match(r"[A-Za-z]:", name) for name in names):
            report.evidence.append(_found("archive_escapes", f"“{shown}” contains files that would unpack outside their folder.", Severity.MEDIUM))
        programs = [name for name in names if _RUNNABLE.search(name.strip().rstrip("."))]
        if programs:
            report.evidence.append(_found("program_inside", f"“{shown}” contains a program: {programs[0][:80]}.", Severity.HIGH))
        elif any(_ARCHIVE_NAME.search(name) for name in names):
            report.evidence.append(_found("nested_archive", f"“{shown}” contains another archive.", Severity.LOW))


def _pdf(report: FileReport, shown: str, data: bytes) -> None:
    texts, budget = [data[:MAX_INFLATE]], MAX_INFLATE
    # A view, not a copy: a file of nothing but "stream" lines would otherwise copy megabytes for each one.
    view = memoryview(data)
    # Names can hide in compressed streams; unpacked with a limit.
    for tried, match in enumerate(re.finditer(rb"stream\r?\n", data)):
        if budget <= 0 or tried >= MAX_STREAMS:
            break
        try:
            inflater = zlib.decompressobj()
            piece = inflater.decompress(view[match.end():match.end() + MAX_INFLATE], budget)
        except zlib.error:
            continue
        budget -= len(piece)
        texts.append(piece)
    seen = set()
    for text in texts:
        for name, (code, severity, what) in _PDF_ACTIONS.items():
            if code not in seen and re.search(re.escape(name) + rb"(?![A-Za-z])", text):
                seen.add(code)
                report.evidence.append(_found(code, f"“{shown}” {what}.", severity))
        report.links += [uri.decode("latin-1", "replace") for uri in _URI.findall(text)][:50]
    if "pdf_script" in seen and re.search(rb"/OpenAction|/AA\b", b"".join(texts)[:MAX_INFLATE]):
        report.evidence.append(_found("pdf_autorun", f"“{shown}” runs its script as soon as it is opened.", Severity.HIGH))

"""Host names: who owns them, and whether they imitate someone. No network."""
from __future__ import annotations

import ipaddress
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from publicsuffixlist import PublicSuffixList

_SUFFIXES = PublicSuffixList()
_KNOWN_SUFFIXES = PublicSuffixList(accept_unknown=False)

FREEMAIL = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "ymail.com", "aol.com", "icloud.com", "me.com",
    "proton.me", "protonmail.com", "gmx.com", "gmx.de", "gmx.net", "mail.com", "mail.ru", "yandex.com", "yandex.ru", "zoho.com", "zohomail.in", "rediffmail.com", "tutanota.com", "web.de",
})
SHORTENERS = frozenset({
    "bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "is.gd", "buff.ly", "rebrand.ly", "cutt.ly", "rb.gy", "shorturl.at", "tiny.cc", "t.ly", "bl.ink", "s.id", "v.gd", "qrco.de", "short.io", "lnkd.in", "surl.li", "urlz.fr", "soo.gd",
})


@dataclass(frozen=True)
class Brand:
    name: str
    domains: frozenset[str]
    # Also an ordinary word or very short, so on its own it says little.
    ambiguous: bool = False


def _brand(name: str, *domains: str, ambiguous: bool = False) -> Brand:
    return Brand(name, frozenset(domains), ambiguous)


# Names that scams often borrow. Not a list of everyone who can be imitated.
BRANDS = (
    _brand("paypal", "paypal.com", "paypal.me", "paypalobjects.com"), _brand("microsoft", "microsoft.com", "office.com", "office365.com", "live.com", "outlook.com", "sharepoint.com", "onmicrosoft.com", "microsoftonline.com", "azure.com", "windows.com", "aka.ms"),
    _brand("office365", "office365.com", "office.com", "microsoft.com"), _brand("outlook", "outlook.com", "office.com", "microsoft.com", "live.com", ambiguous=True), _brand("google", "google.com", "gmail.com", "googlemail.com", "youtube.com", "goo.gl", "google.co.in", "google.co.uk", "withgoogle.com"),
    _brand("gmail", "gmail.com", "google.com"), _brand("apple", "apple.com", "icloud.com", "me.com", ambiguous=True), _brand("icloud", "icloud.com", "apple.com"),
    _brand("amazon", "amazon.com", "amazon.in", "amazon.co.uk", "amazon.de", "amazonaws.com", "amazon.jobs", "amazonses.com", "amazonpay.in"), _brand("netflix", "netflix.com"), _brand("facebook", "facebook.com", "facebookmail.com", "fb.com", "meta.com"),
    _brand("instagram", "instagram.com", "facebookmail.com", "meta.com"), _brand("whatsapp", "whatsapp.com", "meta.com"), _brand("linkedin", "linkedin.com", "lnkd.in"), _brand("dropbox", "dropbox.com", "dropboxmail.com"), _brand("docusign", "docusign.com", "docusign.net"),
    _brand("adobe", "adobe.com", "adobesign.com"), _brand("coinbase", "coinbase.com"), _brand("binance", "binance.com"), _brand("metamask", "metamask.io"), _brand("stripe", "stripe.com", ambiguous=True), _brand("github", "github.com", "githubusercontent.com"),
    _brand("dhl", "dhl.com", "dhl.de", ambiguous=True), _brand("fedex", "fedex.com"), _brand("ups", "ups.com", ambiguous=True), _brand("usps", "usps.com", "usps.gov", ambiguous=True),
    _brand("chase", "chase.com", "jpmorgan.com", ambiguous=True), _brand("wellsfargo", "wellsfargo.com"), _brand("bankofamerica", "bankofamerica.com", "bofa.com"), _brand("citibank", "citi.com", "citibank.com", "citibank.co.in"), _brand("hsbc", "hsbc.com", "hsbc.co.uk", "hsbc.co.in"),
    _brand("barclays", "barclays.co.uk", "barclays.com"), _brand("americanexpress", "americanexpress.com", "aexp.com"), _brand("mastercard", "mastercard.com"), _brand("irs", "irs.gov", ambiguous=True),
    _brand("sbi", "sbi.co.in", "onlinesbi.sbi", "onlinesbi.com", "sbicard.com", ambiguous=True), _brand("hdfcbank", "hdfcbank.com", "hdfcbank.net", "hdfcbank.bank.in"), _brand("hdfc", "hdfcbank.com", "hdfcbank.net", "hdfc.com", "hdfcbank.bank.in"), _brand("icicibank", "icicibank.com", "icicibank.bank.in"), _brand("icici", "icicibank.com", "icicidirect.com", "iciciprulife.com", "icicibank.bank.in"),
    _brand("axisbank", "axisbank.com", "axisbank.bank.in"), _brand("kotak", "kotak.com", "kotak.bank.in"), _brand("paytm", "paytm.com", "paytmbank.com"), _brand("phonepe", "phonepe.com"), _brand("flipkart", "flipkart.com"), _brand("razorpay", "razorpay.com"), _brand("incometax", "incometax.gov.in", "incometaxindia.gov.in"), _brand("uidai", "uidai.gov.in"),
)
_PROTECTED = frozenset(domain for brand in BRANDS for domain in brand.domains)
# Letters of other scripts drawn like Latin ones.
_LOOKS_LIKE = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s", "ԁ": "d", "һ": "h", "ӏ": "l", "ԛ": "q", "ԝ": "w", "к": "k", "м": "m", "т": "t", "в": "b", "н": "h", "ɡ": "g", "ɑ": "a", "ı": "i",
    "α": "a", "ο": "o", "ρ": "p", "ν": "v", "τ": "t", "υ": "u", "κ": "k", "ι": "i", "χ": "x", "ε": "e", "օ": "o", "ո": "n", "ս": "u", "ⅼ": "l", "0": "o", "1": "l", "3": "e", "5": "s", "4": "a", "7": "t", "|": "l", "$": "s", "@": "a",
})


def has_known_suffix(host: str) -> bool:
    """False for something that only looks like a site, such as report.final."""
    try:
        return _KNOWN_SUFFIXES.privatesuffix(host) is not None
    except (ValueError, UnicodeError):
        return False


def is_protected(domain: str) -> bool:
    return domain in _PROTECTED


@lru_cache(maxsize=4096)
def registrable(host: str) -> str:
    """example.co.uk for mail.example.co.uk. The host itself when it has no owner part."""
    host = host.strip(".").lower()
    try:
        return _SUFFIXES.privatesuffix(host) or host
    except (ValueError, UnicodeError):
        return host


def related(first: str, second: str) -> bool:
    if not first or not second:
        return False
    one, two = registrable(first), registrable(second)
    return one == two or any(one in brand.domains and two in brand.domains for brand in BRANDS)


def address_domain(email: str) -> str:
    domain = to_unicode(email.rpartition("@")[2].strip("<> .").lower())
    return domain if "@" in email else ""


def to_unicode(host: str) -> str:
    labels = []
    for label in host.split("."):
        if label.startswith("xn--"):
            try:
                label = label[4:].encode("ascii").decode("punycode")
            except (UnicodeError, ValueError):
                pass
        labels.append(label)
    return ".".join(labels)


def skeleton(text: str) -> str:
    folded = "".join(char for char in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(char))
    return folded.translate(_LOOKS_LIKE).replace("rn", "m").replace("vv", "w").replace("i", "l")


def mixed_scripts(label: str) -> bool:
    scripts = set()
    for char in label:
        if char.isalpha():
            scripts.add("LATIN" if char.isascii() else unicodedata.name(char, "?").split(" ")[0])
    # Japanese and Korean names mix scripts as a matter of course.
    return "LATIN" in scripts and bool(scripts & {"CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE"})


def _within_one(first: str, second: str) -> bool:
    """One letter added, left out, changed, or two neighbours swapped."""
    if abs(len(first) - len(second)) > 1:
        return False
    if len(first) > len(second):
        first, second = second, first
    start = next((index for index, char in enumerate(first) if char != second[index]), len(first))
    if len(first) < len(second):
        return first[start:] == second[start + 1:]
    return first[start + 1:] == second[start + 1:] or (first[start:start + 2] == second[start:start + 2][::-1] and first[start + 2:] == second[start + 2:])


@dataclass(frozen=True)
class Imitation:
    brand: Brand
    kind: str  # "lookalike", "typo" or "borrowed"


@lru_cache(maxsize=4096)
def imitates(host: str) -> Imitation | None:
    """The protected name this host resembles or borrows without belonging to it."""
    shown = to_unicode(host.strip(".").lower())
    owner = registrable(shown)
    if is_protected(owner) or is_protected(registrable(host)):
        return None
    label = owner.split(".")[0]
    for brand in BRANDS:
        if label != brand.name and skeleton(label.replace("-", "")) == skeleton(brand.name) and (not brand.ambiguous or not label.isascii()):
            return Imitation(brand, "lookalike")
    for brand in BRANDS:
        if not brand.ambiguous and len(brand.name) >= 6 and label != brand.name and _within_one(label, brand.name):
            return Imitation(brand, "typo")
    words = {word for part in shown.split(".")[:-1] for word in part.split("-")}
    return next((Imitation(brand, "borrowed") for brand in BRANDS if brand.name in words), None)


def brands_named(text: str) -> tuple[Brand, ...]:
    """Brands a display name mentions, also when spelled with look-alike letters."""
    words = skeleton(text).replace("-", " ").replace("_", " ").replace(".", " ").split()[:40]
    # Letters spaced out: P a y P a l.
    words = "".join(f"{word}" if len(word) == 1 else f" {word} " for word in words).split()
    joined = {"".join(words[start:end]) for start in range(len(words)) for end in range(start + 1, min(len(words), start + 4) + 1)}
    return tuple(brand for brand in BRANDS if skeleton(brand.name) in joined)


def as_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """An address in any spelling a browser accepts: 3232235777, 0xC0.0xA8.1.1, 192.168.257."""
    host = host.strip("[]")
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    parts = host.rstrip(".").split(".")
    if not 1 <= len(parts) <= 4:
        return None
    numbers = []
    for part in parts:
        try:
            numbers.append(int(part, 16) if part[:2].lower() == "0x" else int(part, 8) if len(part) > 1 and part[0] == "0" else int(part) if part.isascii() and part.isdigit() else -1)
        except ValueError:
            return None
    if any(number < 0 or number > 255 for number in numbers[:-1]) or numbers[-1] < 0 or numbers[-1] >= 256 ** (5 - len(numbers)):
        return None
    value = numbers[-1] + sum(number << (8 * (3 - index)) for index, number in enumerate(numbers[:-1]))
    return ipaddress.IPv4Address(value)

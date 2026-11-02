"""What a source's licence lets a clip do, and how the credit has to word it.

Sources describe licences however they like: yt-dlp gives "by-sa", "Creative Commons
Attribution license (reuse allowed)" or a URL, and Wikimedia Commons "CC BY-SA 4.0".
This reads those into one shape, and anything unclear is quoted rather than guessed at.
It decides what the credit says, not whether a use is lawful: only a person can
know that, so a licence with conditions a clip might break sends clips to review.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_CC_HOME = "https://creativecommons.org"
_CC_PATH = re.compile(r"creativecommons\.org/(?P<terms>licenses/by[a-z-]*(?:/\d\.\d)?)(?:/(?P<rest>[^/?#\s]+))?")
_CC_DEED = re.compile(r"deed|legalcode")
# Every word a Creative Commons label is made of. Anything left over means the label
# says something else too, such as "Attribution required, all rights reserved".
_CC_LABEL_WORDS = re.compile(
    r"\b(?:creative\s*commons|cc|attribution|by|license|licence|unported|international|generic|reuse allowed|"
    r"non[\s-]?commercial|nc|no[\s-]?deriv\w*|nd|share[\s-]?alike|sa|\d\.\d)\b|[()\-\s]"
)
_CC_ELEMENTS = (
    ("nc", re.compile(r"non[\s-]?commercial|\bnc\b")),
    ("nd", re.compile(r"no[\s-]?deriv|\bnd\b")),
    ("sa", re.compile(r"share[\s-]?alike|\bsa\b")),
)
# Whole labels only, as with _CC_LABEL_WORDS. "Not public domain" and "Public domain in
# the United States" say something narrower, and a credit must not claim more than they do.
_US_GOVERNMENT = re.compile(
    r"(?:(?:a )?work of (?:the )?)?(?:u\.?s\.?|united states)(?: federal)? government(?: work)?|pd-usgov(?:-[\w-]+)?"
)
_CC_ZERO_WORDS = re.compile(r"\b(?:creative\s*commons|cc0|cc|zero|public\s*domain|dedication|universal|v?1\.0)\b|[(),\-\s]")
_CC_ZERO_NAME = re.compile(r"\bcc0\b|\bcc[\s-]zero\b|creative\s*commons\s+zero")
_PD_MARK = re.compile(r"(?:(?:creative\s*commons|cc) )?public\s*domain mark(?: 1\.0)?")
_PUBLIC_DOMAIN = re.compile(r"public\s*domain(?: work| dedication)?|pd")
_PD_LINKS = (
    ("cc0", "creativecommons.org/publicdomain/zero"),
    ("mark", "creativecommons.org/publicdomain/mark"),
    ("plain", "creativecommons.org/licenses/publicdomain"),
)
_STANDARD = re.compile(r"standard (?:youtube )?license")
# Values that fill a field without saying anything, so only the link can tell us more.
_PLACEHOLDER = re.compile(r"none|unknown|n/?a|not (?:specified|set|available)|-+")
_RIGHTS_RESERVED = re.compile(r"\ball[\s-]rights[\s-]reserved\b|^(?:\u00a9|copyright)|^(?:private|proprietary)$")
_REVIEW = "so clips wait for review"
# Not a hold: the owner's own videos look just like this.
NO_OPEN_LICENSE_NOTICE = "source license: no open license found, so make sure you have permission to use this video"


@dataclass(frozen=True)
class SourceLicense:
    name: str
    url: str = ""
    kind: str = "other"  # attribution | share_alike | restricted | public_domain | us_government | reserved | other
    statement: str = ""  # the line for the description; empty if it grants nothing worth stating
    note: str = ""  # why a person should look first; empty if a clip may go straight out

    @property
    def needs_review(self) -> bool:
        return bool(self.note)

    @property
    def notice(self) -> str:
        """The job warning that tells the owner which licence a pasted video has."""
        if self.needs_review:
            return f"source license: {self.name} {self.note}, {_REVIEW}"
        return f"source license: {self.name}. Each description carries the credit it asks for"


def _with_link(text: str, url: str) -> str:
    return f"{text} {url}" if url else text


def _creative_commons(label: str, link: str) -> Optional[SourceLicense]:
    lowered = link.lower()
    path = _CC_PATH.search(lowered)
    # /3.0/de/ and /3.0/igo/ are ported licences, with their own legal text.
    ported = bool(path and path.group("rest") and not _CC_DEED.match(path.group("rest")))
    other_page = "creativecommons.org" in lowered and not path
    if _CC_LABEL_WORDS.sub("", label) or ported or other_page:
        return None
    if not path and not re.search(r"\battribution\b|\bby\b", label):
        return None
    words = f"{label} {path.group('terms') if path else ''}"
    elements = [element for element, pattern in _CC_ELEMENTS if pattern.search(words)]
    code = "-".join(["by", *elements])
    versions = set(re.findall(r"\b\d\.\d\b", words))
    if len(versions) > 1:
        return None
    version = versions.pop() if versions else ""
    name = f"CC {code.upper()} {version}".strip()
    # With no version, this address opens the current deed.
    url = link or f"{_CC_HOME}/licenses/{code}/" + (f"{version}/" if version else "")
    statement = f"Licensed under {name}: {url}"
    forbids = [what for element, what in (("nc", "commercial use"), ("nd", "edits")) if element in elements]
    if forbids:
        return SourceLicense(name, url, "restricted", statement, f"does not allow {' or '.join(forbids)}")
    if "sa" in elements:
        return SourceLicense(name, url, "share_alike",
                             f"{statement}\nThis edited version is shared under the same license.",
                             "requires edits to be shared under the same license")
    return SourceLicense(name, url, "attribution", statement)


def _public_domain_label(label: str) -> str:
    if _US_GOVERNMENT.fullmatch(label):
        return "us_government"
    if _CC_ZERO_NAME.search(label) and not _CC_ZERO_WORDS.sub("", label):
        return "cc0"
    if _PD_MARK.fullmatch(label):
        return "mark"
    return "plain" if _PUBLIC_DOMAIN.fullmatch(label) else ""


def _public_domain(label: str, link: str) -> Optional[SourceLicense]:
    """A work with no copyright to license. The label and any Creative Commons link have to agree."""
    lowered = link.lower()
    by_label = _public_domain_label(label)
    by_link = next((kind for kind, path in _PD_LINKS if path in lowered), "")
    if (label and not by_label) or ("creativecommons.org" in lowered and not by_link):
        return None
    # A plain "public domain" does not contradict a link saying which kind it is.
    if by_label and by_link and by_label not in ("plain", by_link):
        return None
    kind = by_link or by_label
    if kind == "us_government":
        return SourceLicense(
            "U.S. government work", link, "us_government",
            _with_link("U.S. government work, not subject to copyright in the United States.", link))
    if kind == "cc0":
        link = link or f"{_CC_HOME}/publicdomain/zero/1.0/"
        return SourceLicense("CC0 1.0", link, "public_domain", f"Dedicated to the public domain under CC0 1.0: {link}")
    if kind == "mark":
        link = link or f"{_CC_HOME}/publicdomain/mark/1.0/"
        return SourceLicense("Public Domain Mark 1.0", link, "public_domain",
                             f"Marked as public domain (Public Domain Mark 1.0): {link}")
    return SourceLicense("Public domain", link, "public_domain", _with_link("Public domain.", link)) if kind else None


def parse_license(raw: object, url: object = "") -> Optional[SourceLicense]:
    """Read a source's licence. ``None`` means it offers no open licence at all."""
    label = " ".join(str(raw or "").split())
    link = str(url or "").strip()
    if label.lower().startswith(("http://", "https://")):
        # Some extractors give the licence's address as its name.
        link, label = link or label, ""
    text = label.lower()
    if _PLACEHOLDER.fullmatch(text):
        label = text = ""
    if not text and not link or _STANDARD.fullmatch(text):
        return None
    name = label or link
    if _RIGHTS_RESERVED.search(text):
        # Quoting this in a description would read as if it were a licence for the clip.
        return SourceLicense(name, link, "reserved", "", "offers no reuse without permission")
    return _public_domain(text, link) or _creative_commons(text, link) or SourceLicense(
        name, link, "other", _with_link(f"License: {name}", link if label else ""), "was not recognised")

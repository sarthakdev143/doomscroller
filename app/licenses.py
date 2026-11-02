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
_CC_PATH = re.compile(r"creativecommons\.org/licenses/by[a-z-]*(?:/\d\.\d)?")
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
_US_GOVERNMENT = re.compile(r"\b(?:u\.?s\.?|united states)(?: federal)? government\b|\bpd-usgov")
_CC_ZERO = re.compile(r"\bcc0\b|\bcc[\s-]zero\b|creative\s*commons\s+zero|publicdomain/zero")
_PD_MARK = re.compile(r"public domain mark|publicdomain/mark")
_PUBLIC_DOMAIN = re.compile(r"public\s*domain|\bpd-\w")
_REVIEW = "so clips wait for review"


@dataclass(frozen=True)
class SourceLicense:
    name: str
    url: str = ""
    kind: str = "other"  # attribution | share_alike | restricted | public_domain | us_government | other
    statement: str = ""  # the line for the description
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
    path = _CC_PATH.search(link.lower())
    named = (bool(label) and not _CC_LABEL_WORDS.sub("", label)
             and re.search(r"\battribution\b|\bby\b", label) is not None)
    if not path and not named:
        return None
    words = f"{label} {path.group(0) if path else ''}"
    elements = [element for element, pattern in _CC_ELEMENTS if pattern.search(words)]
    code = "-".join(["by", *elements])
    version = re.search(r"\b\d\.\d\b", words)
    version = version.group(0) if version else ""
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


def parse_license(raw: object, url: object = "") -> Optional[SourceLicense]:
    """Read a source's licence. ``None`` means it offers no open licence at all."""
    label = " ".join(str(raw or "").split())
    link = str(url or "").strip()
    if label.lower().startswith(("http://", "https://")):
        # Some extractors give the licence's address as its name.
        link, label = link or label, ""
    text = label.lower()
    if not text and not link or "standard youtube license" in text:
        return None
    name = label or link
    known = f"{text} {link.lower() if 'creativecommons.org' in link.lower() else ''}".strip()
    if "rights reserved" not in text:
        if _US_GOVERNMENT.search(known):
            return SourceLicense(
                "U.S. government work", link, "us_government",
                _with_link("U.S. government work, not subject to copyright in the United States.", link))
        if _CC_ZERO.search(known):
            link = link or f"{_CC_HOME}/publicdomain/zero/1.0/"
            return SourceLicense("CC0 1.0", link, "public_domain", f"Dedicated to the public domain under CC0 1.0: {link}")
        if _PD_MARK.search(known):
            link = link or f"{_CC_HOME}/publicdomain/mark/1.0/"
            return SourceLicense("Public Domain Mark 1.0", link, "public_domain",
                                 f"Marked as public domain (Public Domain Mark 1.0): {link}")
        if _PUBLIC_DOMAIN.search(known):
            return SourceLicense("Public domain", link, "public_domain", _with_link("Public domain.", link))
        found = _creative_commons(text, link)
        if found:
            return found
    return SourceLicense(name, link, "other", _with_link(f"License: {name}", link if label else ""), "was not recognised")

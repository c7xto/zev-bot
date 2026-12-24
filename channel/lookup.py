"""company_lookup: the single controlled company lookup tool for the channel proof.

It reads ONLY fixtures/synthetic/company_facts.md and returns evidence lines with a
source reference, a partial result naming the missing detail, or a clear not_found.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FACTS_PATH = REPO / "fixtures" / "synthetic" / "company_facts.md"
SOURCE_REL = "fixtures/synthetic/company_facts.md"

_FACT_RE = re.compile(r"^\s*-\s*([^:]+):\s*(.+?)\s*$")
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_EXPIRY_WORDS = ("expir", "valid", "renew", "due", "until", "end date")
_COMPANY_SUFFIXES = {"llc", "ltd", "limited", "co", "company", "the", "inc", "fze", "fzco"}
# topic word -> word that appears in the fact label
_ALIASES = {
    "license": "licence", "licence": "licence", "trade": "licence",
    "vat": "vat", "trn": "vat", "tax": "vat",
    "insurance": "insurance", "policy": "insurance", "insured": "insurance",
    "partner": "partners", "partners": "partners", "owner": "partners",
    "owners": "partners", "shareholder": "partners", "shareholders": "partners",
    "name": "name",
}


def _norm_company(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return " ".join(w for w in words if w not in _COMPANY_SUFFIXES)


def _load_facts(path: Path) -> list[tuple[int, str, str]]:
    facts = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        m = _FACT_RE.match(line)
        if m:
            facts.append((lineno, m.group(1).strip(), m.group(2).strip()))
    return facts


def company_lookup(company: str, topic: str, facts_path: Path = FACTS_PATH) -> dict:
    """Look up one topic for one company in the synthetic company facts file."""
    company = (company or "").strip()
    topic = (topic or "").strip()
    base = {"tool": "company_lookup", "company": company, "topic": topic, "source_file": SOURCE_REL}
    if not company or not topic:
        return {**base, "status": "not_found", "evidence": [],
                "missing": ["both 'company' and 'topic' are required"]}

    facts = _load_facts(facts_path)
    name_fact = next((f for f in facts if f[1].lower() == "name"), None)
    q = _norm_company(company)
    on_file = _norm_company(name_fact[2]) if name_fact else ""
    if not q or not on_file or not (q in on_file or on_file in q):
        return {**base, "status": "not_found", "evidence": [],
                "missing": [f"no record for company '{company}' in {SOURCE_REL}"]}

    words = [_ALIASES.get(w, w) for w in re.findall(r"[a-z]+", topic.lower().replace("license", "licence"))]
    keys = {w for w in words if w in set(_ALIASES.values())}
    matches = [f for f in facts if f[1].lower() != "name" and any(k in f[1].lower() for k in keys)]
    if not matches:
        return {**base, "status": "not_found", "evidence": [],
                "missing": [f"no fact about '{topic}' for {name_fact[2]} in {SOURCE_REL}"]}

    evidence = [{"text": f"{label}: {value}", "source": f"{SOURCE_REL}#L{lineno}"}
                for lineno, label, value in matches]
    missing = []
    wants_date = any(w in topic.lower() for w in _EXPIRY_WORDS)
    if wants_date:
        for _lineno, label, value in matches:
            if not _DATE_RE.search(value):
                missing.append(f"expiry/validity date for '{label}' is not stated in {SOURCE_REL}")
    status = "partial" if missing else "found"
    return {**base, "status": status, "company_on_file": name_fact[2],
            "evidence": evidence, "missing": missing}

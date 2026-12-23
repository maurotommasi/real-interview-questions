#!/usr/bin/env python3
"""HIPAA healthcare architecture guard on Google Cloud, in miniature.

Pure Python standard library. Run: python3 hipaa_gcp_guard.py
Models: organisation, folder and project hierarchy with policy checks,
a Shared VPC subnet allocation check, a CMEK key use audit record,
a VPC Service Controls perimeter egress check, DLP style
de-identification of clinical notes, separation of identified clinical
data from de-identified analytics data with different access lists and
retention, an audit chain from a person to a key use to a record, and
a clinician AI assistant guard that blocks protected health
information from leaving the perimeter.
"""
import re
from dataclasses import dataclass, field

ORG = "hospital.example.org"
PERIMETER = "hipaa-perimeter"
POLICY_VERSION = "org-policy-2026-12-22"

# 1. Hierarchy: org, folders, projects, with policy checks.
@dataclass
class Project:
    name: str
    folder: str
    perimeter: str
    cmek: bool
    public_ip: bool

FOLDERS = ["clinical", "analytics", "shared-services", "security"]
PROJECTS = [
    Project("clinical-ehr-prod", "clinical", PERIMETER, True, False),
    Project("clinical-imaging-prod", "clinical", PERIMETER, True, False),
    Project("analytics-deid-prod", "analytics", PERIMETER, True, False),
    Project("shared-vpc-host", "shared-services", PERIMETER, True, False),
    Project("security-audit-prod", "security", PERIMETER, True, False),
    Project("rogue-sandbox", "clinical", "none", False, True),
]

def policy_check(p):
    problems = []
    if p.perimeter != PERIMETER:
        problems.append("outside perimeter")
    if not p.cmek:
        problems.append("no CMEK")
    if p.public_ip:
        problems.append("public IP allowed")
    return problems

# 2. Shared VPC: host project owns the network, service projects attach.
@dataclass
class Subnet:
    name: str
    cidr_size: int
    used: int
    project: str

SUBNETS = [
    Subnet("gke-clinical", 256, 180, "clinical-ehr-prod"),
    Subnet("gke-imaging", 256, 96, "clinical-imaging-prod"),
    Subnet("analytics-workers", 128, 40, "analytics-deid-prod"),
]

def subnet_report(s):
    free = s.cidr_size - s.used
    pct = round(100.0 * s.used / s.cidr_size, 1)
    return free, pct

# 3. CMEK: every key use is recorded with the person and the purpose.
@dataclass
class KeyUse:
    key_id: str
    person: str
    project: str
    operation: str
    record_id: str

KEY_USES = [
    KeyUse("ehr-key-1", "dr.lee@hospital.example.org", "clinical-ehr-prod", "decrypt", "rec-1001"),
    KeyUse("ehr-key-1", "dr.lee@hospital.example.org", "clinical-ehr-prod", "decrypt", "rec-1002"),
    KeyUse("img-key-1", "tech.park@hospital.example.org", "clinical-imaging-prod", "encrypt", "img-2001"),
]

# 4. VPC Service Controls: egress allowed only inside the perimeter.
INSIDE = {"clinical-ehr-prod", "clinical-imaging-prod", "analytics-deid-prod",
          "shared-vpc-host", "security-audit-prod", "vertex-ai-inside"}

def egress_check(source, destination):
    if source in INSIDE and destination in INSIDE:
        return "ALLOW"
    return "DENY"

# 5. DLP style de-identification: find and redact direct identifiers.
PATTERNS = [
    ("PERSON_NAME", re.compile(r"Patient:\s*[A-Z][a-z]+ [A-Z][a-z]+")),
    ("MRN", re.compile(r"MRN\s*\d{7}")),
    ("DATE", re.compile(r"\b\d{4}-\d{2}-\d{2}\b")),
    ("PHONE", re.compile(r"\b\d{3}-\d{3}-\d{4}\b")),
    ("EMAIL", re.compile(r"[\w.]+@[\w.]+")),
]
REDACT = {"PERSON_NAME": "[NAME]", "MRN": "[MRN]", "DATE": "[DATE]",
          "PHONE": "[PHONE]", "EMAIL": "[EMAIL]"}

NOTES = [
    "Patient: Maria Rossi MRN 1234567 visit 2026-11-04 call 555-014-2200 email maria.rossi@mail.example asthma review, lungs clear.",
    "Patient: James Carter MRN 7654321 visit 2026-11-09 call 555-014-3311 email james.carter@mail.example diabetes check, dose unchanged.",
    "Ward round summary: two patients stable, no names recorded in this note.",
]

def deidentify(note):
    counts = {}
    out = note
    for kind, pat in PATTERNS:
        found = pat.findall(out)
        if found:
            counts[kind] = counts.get(kind, 0) + len(found)
            out = pat.sub(REDACT[kind], out)
    return out, counts

# 6. Separation: identified clinical data and de-identified analytics data.
@dataclass
class Dataset:
    name: str
    identified: bool
    access: list = field(default_factory=list)
    retention_days: int = 0

CLINICAL = Dataset("clinical_identified", True,
                   ["clinicians", "billing"], 2555)
ANALYTICS = Dataset("analytics_deidentified", False,
                    ["analysts", "researchers"], 365)

def can_access(person_group, dataset):
    return person_group in dataset.access

# 7. Audit chain: person to key use to record access, in one trail.
def audit_chain(person, record_id):
    trail = []
    for ku in KEY_USES:
        if ku.person == person and ku.record_id == record_id:
            trail.append(f"person {person} used key {ku.key_id} ({ku.operation}) "
                         f"in {ku.project} to reach record {record_id}")
    return trail

# 8. AI assistant guard: PHI never leaves the perimeter.
def assistant_guard(prompt, destination):
    _, counts = deidentify(prompt)
    has_phi = sum(counts.values()) > 0
    if has_phi:
        return "BLOCK: prompt contains PHI, count " + str(sum(counts.values()))
    if destination not in INSIDE:
        return "BLOCK: destination outside perimeter"
    return "ALLOW: no PHI found, destination inside perimeter"

def main():
    print("Google Solution Architect interview demo: HIPAA healthcare on GCP")
    print(f"org {ORG}, perimeter {PERIMETER}, policy {POLICY_VERSION}")
    print(f"folders: {', '.join(FOLDERS)}")
    ok = 0
    for p in PROJECTS:
        problems = policy_check(p)
        if problems:
            print(f"project {p.name} in folder {p.folder}: FAIL {', '.join(problems)}")
        else:
            ok += 1
            print(f"project {p.name} in folder {p.folder}: PASS")
    print(f"projects passing policy: {ok} of {len(PROJECTS)}")
    for s in SUBNETS:
        free, pct = subnet_report(s)
        print(f"subnet {s.name} for {s.project}: used {s.used} of {s.cidr_size} addresses, {pct} percent, free {free}")
    print(f"key uses recorded: {len(KEY_USES)}")
    for ku in KEY_USES:
        print(f"key use: {ku.person} {ku.operation} with {ku.key_id} in {ku.project} for {ku.record_id}")
    print(f"egress clinical-ehr-prod to analytics-deid-prod: {egress_check('clinical-ehr-prod', 'analytics-deid-prod')}")
    print(f"egress clinical-ehr-prod to external-model-api: {egress_check('clinical-ehr-prod', 'external-model-api')}")
    total = 0
    for i, note in enumerate(NOTES, 1):
        clean, counts = deidentify(note)
        n = sum(counts.values())
        total += n
        print(f"note {i}: findings {n} {counts}")
        print(f"note {i} de-identified: {clean}")
    print(f"total DLP findings across {len(NOTES)} notes: {total}")
    print(f"clinical dataset: identified {CLINICAL.identified}, access {CLINICAL.access}, retention {CLINICAL.retention_days} days")
    print(f"analytics dataset: identified {ANALYTICS.identified}, access {ANALYTICS.access}, retention {ANALYTICS.retention_days} days")
    print(f"analyst can read clinical: {can_access('analysts', CLINICAL)}")
    print(f"analyst can read analytics: {can_access('analysts', ANALYTICS)}")
    print(f"clinician can read clinical: {can_access('clinicians', CLINICAL)}")
    for line in audit_chain("dr.lee@hospital.example.org", "rec-1001"):
        print(f"audit chain: {line}")
    print(f"assistant inside, with PHI: {assistant_guard('Summarise Patient: Maria Rossi MRN 1234567', 'vertex-ai-inside')}")
    print(f"assistant outside, no PHI: {assistant_guard('Explain asthma in plain words', 'external-model-api')}")
    print(f"assistant inside, no PHI: {assistant_guard('Explain asthma in plain words', 'vertex-ai-inside')}")
    assert ok == 5
    assert egress_check("clinical-ehr-prod", "external-model-api") == "DENY"
    assert total == 10
    assert can_access("analysts", CLINICAL) is False
    assert assistant_guard("Explain asthma in plain words", "vertex-ai-inside").startswith("ALLOW")
    print("ALL TESTS PASSED")

if __name__ == "__main__":
    main()

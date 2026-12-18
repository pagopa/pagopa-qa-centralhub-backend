"""Configuration of the APIM map (docs/ea-map/DESIGN-apim.md). Pure data, no logic."""

from __future__ import annotations

ENVS: tuple[str, ...] = ("dev", "uat", "prod")
INFRA_REPO = "pagopa-infra"
FEATURE_KEY = "ea_apim"

# Bumped when the extract changes shape or content: snapshots of an older extractor are re-read.
EXTRACTOR_VERSION = 1
# templatefile()/file() can point at files not downloaded on the first pass: fetch and re-run.
MAX_FILE_PASSES = 2

# Advisory locks (669–673 are taken by SANP Health, flaky and the status page).
CODE_LOCK_ID = 674
LIVE_LOCK_ID = 675

RUN_KINDS = ("code", "live")
RUN_TRIGGERS = ("beat", "manual")
RUN_STATUSES = ("running", "success", "partial", "failed")
MODEL_SOURCES = ("code", "live")

# ARM API of API Management read by the live job (same version as the apim-map tool).
ARM_API_VERSION = "2022-08-01"
ARM_BASE = "https://management.azure.com"
ARM_SCOPE = "https://management.azure.com/.default"

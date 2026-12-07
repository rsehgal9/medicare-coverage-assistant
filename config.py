"""Every tunable parameter lives here, so an eval result can record exactly what produced it."""
from pathlib import Path

# --- Paths ---
ROOT = Path(__file__).parent
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
CHROMA_DIR = DATA_DIR / "chroma"
COLLECTION_NAME = "ncd_chunks"

# --- Source: CMS Coverage API (no key needed for NCDs) ---
COVERAGE_API_BASE = "https://api.coverage.cms.gov/v1"
# Public, human-readable page for a citation. Takes the internal document_id, not the display ID.
MCD_NCD_URL = "https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid={document_id}&ncdver={version}"

# NCD display IDs (e.g. "220.1") that make up the corpus: active imaging policies,
# plus retired 220.6.2 to test that answers cite its replacement, 220.6.17.
NCD_IDS = [
    "30.9",
    "210.14",
    "220.1", "220.2", "220.4", "220.5",
    "220.6.1", "220.6.8", "220.6.13", "220.6.17", "220.6.19",
    "220.9", "220.10", "220.11", "220.13",
    "220.6.2",
]
# Real imaging NCDs deliberately left out of the index, so questions about them are
# plausible Medicare coverage questions the corpus cannot answer (expected: refusal).
HOLDOUT_IDS = ["220.6.9", "220.12"]
assert not set(NCD_IDS) & set(HOLDOUT_IDS), "a holdout NCD is in the corpus"

# --- Chunking ---
CHUNK_MAX_CHARS = 1200
CHUNK_MIN_CHARS = 200
CHUNK_OVERLAP = 100

# --- Retrieval ---
TOP_K = 5
# Refuse before calling the model when the top-1 score is below this. Set from the 2026-12-07
# eval: it sits between the off-topic question (0.259) and the lowest answerable one (0.599).
# It guards off-topic queries only; on-topic-but-unanswerable ones score like answerable ones
# and are left to the model's grounding instruction.
SIMILARITY_THRESHOLD = 0.45

# --- Models ---
EMBED_MODEL = "all-MiniLM-L6-v2"
GENERATION_MODEL = "claude-opus-5-5"
GENERATION_EFFORT = "medium"  # Opus 5.5's default, pinned so eval results record it
GENERATION_MAX_TOKENS = 16000
# Per-request HTTP timeout, so a stalled connection fails and is retried instead of hanging.
GENERATION_TIMEOUT_S = 120

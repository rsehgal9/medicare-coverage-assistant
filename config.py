"""Every tunable parameter lives here, so an eval result can record exactly what produced it."""
from pathlib import Path

# --- Paths ---
ROOT = Path(__file__).parent
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
CHROMA_DIR = DATA_DIR / "chroma"

# --- Source: CMS Coverage API (no key needed for NCDs) ---
COVERAGE_API_BASE = "https://api.coverage.cms.gov/v1"
# Public, human-readable page for a citation. Takes the internal document_id, not the display ID.
MCD_NCD_URL = "https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid={document_id}&ncdver={version}"

# NCD display IDs (e.g. "220.1") that make up the corpus. Start with one, end to end.
NCD_IDS = ["220.1"]

# --- Chunking ---
CHUNK_MAX_CHARS = 1200
CHUNK_OVERLAP = 100

# --- Retrieval ---
TOP_K = 5
# Set empirically from the score distributions of answerable vs unanswerable eval questions.
SIMILARITY_THRESHOLD = None

# --- Models ---
EMBED_MODEL = "all-MiniLM-L6-v2"
GENERATION_MODEL = "claude-sonnet-5-5"

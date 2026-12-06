"""Get raw NCDs onto disk, unchanged. No parsing, no transformation.

The Coverage API addresses an NCD by an internal document_id (e.g. 176), while people
cite the display ID (e.g. "220.1"). We take display IDs, resolve them through the
NCD list report, and save each API response byte-for-byte as data/raw/ncd_<display_id>.json.
"""
import json
import sys
import urllib.request
from pathlib import Path

import config

NCD_LIST_URL = f"{config.COVERAGE_API_BASE}/reports/national-coverage-ncd/"
NCD_DATA_URL = f"{config.COVERAGE_API_BASE}/data/ncd/?ncdid={{document_id}}&ncdver={{version}}"


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=30) as resp:
        return resp.read()


def _load_ncd_index(out_dir: Path, force: bool) -> dict[str, dict]:
    """Map display ID -> list entry. The raw list is cached in out_dir like any other raw file."""
    index_path = out_dir / "ncd_index.json"
    if force or not index_path.exists():
        index_path.write_bytes(_get(NCD_LIST_URL))
    entries = json.loads(index_path.read_bytes())["data"]
    return {e["document_display_id"]: e for e in entries}


def fetch_ncds(ncd_ids: list[str], out_dir: Path, force: bool = False) -> list[Path]:
    """Write one raw JSON file per NCD and return their paths. Skips files already on disk unless force."""
    out_dir.mkdir(parents=True, exist_ok=True)
    index = _load_ncd_index(out_dir, force)

    paths = []
    for ncd_id in ncd_ids:
        path = out_dir / f"ncd_{ncd_id}.json"
        if path.exists() and not force:
            print(f"skip  {ncd_id} (on disk)")
        else:
            entry = index.get(ncd_id)
            if entry is None:
                raise KeyError(f"NCD {ncd_id} is not in the CMS NCD list")
            url = NCD_DATA_URL.format(document_id=entry["document_id"], version=entry["document_version"])
            path.write_bytes(_get(url))
            print(f"fetch {ncd_id} -> {path.name}")
        paths.append(path)
    return paths


if __name__ == "__main__":
    # python -m ingest.fetch [ncd_id ...] [--force]
    args = [a for a in sys.argv[1:] if a != "--force"]
    fetch_ncds(args or config.NCD_IDS, config.RAW_DIR, force="--force" in sys.argv)

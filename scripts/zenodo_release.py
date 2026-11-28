from __future__ import annotations

import datetime
import gzip
import hashlib
import io
import logging
import os
import pathlib
import re
import tarfile
import tomllib
from collections.abc import Callable
from typing import Any

import requests

logger = logging.getLogger(__name__)

ZENODO_API = os.environ.get("ZENODO_API", "https://zenodo.org/api")
CONCEPT_RECID = os.environ.get("ZENODO_CONCEPT_RECID", "22181273")
ARCHIVE = "transformations.tar.gz"
SRC_DIR = pathlib.Path("transformations")
CONSTANTS = pathlib.Path("ioc_cleanup/_constants.py")
DOI_RE = re.compile(r'ZENODO_DOI = "([^"]+)"')
MD5_RE = re.compile(r'"transformations\.tar\.gz": "md5:([0-9a-f]{32})"')
TIMEOUT = 600


def build_archive(src_dir: pathlib.Path, dest: pathlib.Path) -> str:
    # Zeroed mtimes/owners: identical JSONs always give the same md5.
    with dest.open("wb") as fd, gzip.GzipFile(filename="", fileobj=fd, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tar:
            for path in sorted(src_dir.glob("*.json")):
                data = path.read_bytes()
                info = tarfile.TarInfo(f"{src_dir.name}/{path.name}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return hashlib.md5(dest.read_bytes(), usedforsecurity=False).hexdigest()


def update_constants(constants: pathlib.Path, doi: str, md5: str) -> None:
    text = constants.read_text()
    text, n_doi = DOI_RE.subn(f'ZENODO_DOI = "{doi}"', text)
    text, n_md5 = MD5_RE.subn(f'"{ARCHIVE}": "md5:{md5}"', text)
    if (n_doi, n_md5) != (1, 1):
        raise RuntimeError(f"could not patch DOI/md5 in {constants}")
    constants.write_text(text)


def get_draft_url(call: Callable[..., Any], latest_id: int) -> str:
    depositions = call("GET", f"{ZENODO_API}/deposit/depositions", params={"size": 100, "sort": "mostrecent"})
    draft = next(
        (d for d in depositions if str(d.get("conceptrecid")) == CONCEPT_RECID and not d.get("submitted", False)),
        None,
    )
    if draft is not None:
        logger.info("resuming unpublished Zenodo draft %s", draft["id"])
        return str(draft["links"]["latest_draft"])
    new = call("POST", f"{ZENODO_API}/deposit/depositions/{latest_id}/actions/newversion")
    return str(new["links"]["latest_draft"])


def publish(archive: pathlib.Path, version: str, token: str) -> str:
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {token}"
    # Zenodo answers 403 to anonymous-looking clients.
    session.headers["User-Agent"] = "ioc_cleanup-release (+https://github.com/oceanmodeling/ioc_cleanup)"
    session.headers["Accept"] = "application/json"

    def call(method: str, url: str, **kwargs: Any) -> Any:
        r = session.request(method, url, timeout=TIMEOUT, **kwargs)
        if not r.ok:
            raise RuntimeError(f"{method} {url} returned {r.status_code}: {r.text[:2000]}")
        return r.json() if r.content else None

    latest = call("GET", f"{ZENODO_API}/records/{CONCEPT_RECID}/versions/latest")
    draft_url = get_draft_url(call, latest["id"])
    draft = call("GET", draft_url)
    if not draft["files"]:
        call("POST", f"{ZENODO_API}/records/{draft['id']}/draft/actions/files-import")
        draft = call("GET", draft_url)
    # raw/clean/surge are carried over from the previous version; only the archive is replaced.
    for f in draft["files"]:
        if f["filename"] == ARCHIVE:
            call("DELETE", f["links"]["self"])
    with archive.open("rb") as fd:
        call("PUT", f"{draft['links']['bucket']}/{ARCHIVE}", data=fd)
    expected = {f["key"] for f in latest["files"]}
    got = {f["filename"] for f in call("GET", draft_url)["files"]}
    if got != expected:
        raise RuntimeError(f"draft {draft['id']} has {sorted(got)}, expected {sorted(expected)}; left unpublished")
    metadata = draft["metadata"]
    metadata.pop("doi", None)
    metadata["version"] = version
    metadata["publication_date"] = datetime.datetime.now(datetime.UTC).date().isoformat()
    call("PUT", draft_url, json={"metadata": metadata})
    return str(call("POST", f"{draft_url}/actions/publish")["doi"])


def release_version() -> str:
    pkg = tomllib.loads(pathlib.Path("pyproject.toml").read_text())["tool"]["poetry"]["version"]
    return f"v{pkg}+{os.environ.get('GITHUB_SHA', 'local')[:7]}"


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    archive = pathlib.Path(ARCHIVE)
    md5 = build_archive(SRC_DIR, archive)
    current = MD5_RE.search(CONSTANTS.read_text())
    if current and current.group(1) == md5:
        logger.info("transformations unchanged (md5:%s), nothing to publish", md5)
        return
    version = release_version()
    doi = publish(archive, version, os.environ["ZENODO_TOKEN"])
    update_constants(CONSTANTS, doi, md5)
    logger.info("published %s as %s (md5:%s)", version, doi, md5)


if __name__ == "__main__":
    main()

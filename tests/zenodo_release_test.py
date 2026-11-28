from __future__ import annotations

import importlib.util
import pathlib
import shutil
import tarfile

import ioc_cleanup as C

ROOT = pathlib.Path(__file__).parents[1]
_spec = importlib.util.spec_from_file_location("zenodo_release", ROOT / "scripts" / "zenodo_release.py")
assert _spec is not None and _spec.loader is not None
Z = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(Z)


def test_build_archive_is_reproducible(tmp_path):
    md5_a = Z.build_archive(ROOT / "transformations", tmp_path / "a.tar.gz")
    md5_b = Z.build_archive(ROOT / "transformations", tmp_path / "b.tar.gz")
    assert md5_a == md5_b
    with tarfile.open(tmp_path / "a.tar.gz") as tar:
        names = tar.getnames()
    assert len(names) == len(list((ROOT / "transformations").glob("*.json")))
    # resolve_transformation_dir relies on a single top-level transformations/ dir
    assert all(name.startswith("transformations/") for name in names)


def test_update_constants(tmp_path):
    constants = tmp_path / "_constants.py"
    shutil.copy(ROOT / "ioc_cleanup" / "_constants.py", constants)
    Z.update_constants(constants, "10.5281/zenodo.1", "0" * 32)
    text = constants.read_text()
    assert 'ZENODO_DOI = "10.5281/zenodo.1"' in text
    assert f'"{C._constants.TRANSFORMATIONS_ARCHIVE}": "md5:{"0" * 32}"' in text


def test_patterns_match_current_constants():
    text = (ROOT / "ioc_cleanup" / "_constants.py").read_text()
    assert Z.DOI_RE.search(text).group(1) == C._constants.ZENODO_DOI
    assert f"md5:{Z.MD5_RE.search(text).group(1)}" == C._constants.REGISTRY.registry[Z.ARCHIVE]


def test_get_draft_url_resumes_existing_draft():
    calls = []

    def call(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return [
            {
                "id": 24629994,
                "conceptrecid": Z.CONCEPT_RECID,
                "submitted": False,
                "links": {"latest_draft": "https://zenodo.org/api/deposit/depositions/24629994"},
            },
        ]

    url = Z.get_draft_url(call, 23241131)
    assert url == "https://zenodo.org/api/deposit/depositions/24629994"
    assert [call[:2] for call in calls] == [("GET", f"{Z.ZENODO_API}/deposit/depositions")]


def test_get_draft_url_creates_version_when_no_draft_exists():
    calls = []

    def call(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if method == "GET":
            return []
        return {"links": {"latest_draft": "https://zenodo.org/api/deposit/depositions/24629994"}}

    url = Z.get_draft_url(call, 23241131)
    assert url == "https://zenodo.org/api/deposit/depositions/24629994"
    assert [call[:2] for call in calls] == [
        ("GET", f"{Z.ZENODO_API}/deposit/depositions"),
        ("POST", f"{Z.ZENODO_API}/deposit/depositions/23241131/actions/newversion"),
    ]

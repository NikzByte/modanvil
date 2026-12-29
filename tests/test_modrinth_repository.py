"""Automated tests for ModrinthRepository with mocked HTTP transport."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from database.models import DependencyKind, RepoFile
from repositories.base_repository import (
    HashVerificationError,
    NetworkError,
    NotFoundError,
    RateLimitError,
    UntrustedDownloadError,
)
from repositories.modrinth_repository import ModrinthRepository


def _build_mock_repo(handler, max_retries: int = 3) -> ModrinthRepository:
    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport)
    return ModrinthRepository(client=client, max_retries=max_retries, sleep_fn=lambda _: None)


def test_search_project_and_versions() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/search":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "project_id": "AANobbMI",
                            "slug": "sodium",
                            "title": "Sodium",
                            "description": "Rendering engine optimization",
                            "author": "jellysquid3",
                            "categories": ["optimization", "fabric"],
                            "downloads": 50000000,
                        }
                    ]
                },
            )
        if request.url.path == "/v2/project/AANobbMI/version":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "ver123",
                        "project_id": "AANobbMI",
                        "name": "Sodium 0.5.8",
                        "version_number": "mc1.20.1-0.5.8",
                        "game_versions": ["1.20.1"],
                        "loaders": ["fabric"],
                        "version_type": "release",
                        "files": [
                            {
                                "url": "https://cdn.modrinth.com/data/AANobbMI/versions/ver123/sodium.jar",
                                "filename": "sodium-fabric-0.5.8.jar",
                                "primary": True,
                                "size": 1234,
                                "hashes": {"sha512": "abc", "sha1": "def"},
                            }
                        ],
                        "dependencies": [
                            {"project_id": "P7dR8mSH", "dependency_type": "required"}
                        ],
                    }
                ],
            )
        return httpx.Response(404)

    repo = _build_mock_repo(handler)
    projects = repo.search_mods("sodium", mc_version="1.20.1", loader="fabric")
    assert len(projects) == 1
    assert projects[0].project_id == "AANobbMI"
    assert projects[0].title == "Sodium"

    versions = repo.get_project_versions("AANobbMI", mc_version="1.20.1", loader="fabric")
    assert len(versions) == 1
    assert versions[0].version_id == "ver123"
    assert versions[0].primary_file is not None
    assert versions[0].dependencies[0].dependency_type == DependencyKind.REQUIRED
    assert versions[0].dependencies[0].project_id == "P7dR8mSH"


def test_download_verifies_sha512_and_rejects_mismatch_or_untrusted_host(tmp_path: Path) -> None:
    payload = b"PK\x03\x04fake-jar-bytes"
    expected_sha512 = hashlib.sha512(payload).hexdigest()
    expected_sha1 = hashlib.sha1(payload).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload)

    repo = _build_mock_repo(handler)

    # Valid download
    good_file = RepoFile(
        url="https://cdn.modrinth.com/data/AANobbMI/versions/v1/sodium.jar",
        filename="../evil/sodium.jar",  # traversal stripped to sodium.jar
        size=len(payload),
        sha512=expected_sha512,
        sha1=expected_sha1,
    )
    out = repo.download_file(good_file, tmp_path)
    assert out.parent == tmp_path
    assert out.name == "sodium.jar"
    assert out.read_bytes() == payload

    # Hash mismatch must fail and leave no file
    bad_hash_file = RepoFile(
        url="https://cdn.modrinth.com/data/AANobbMI/versions/v1/tampered.jar",
        filename="tampered.jar",
        sha512="0" * 128,
    )
    with pytest.raises(HashVerificationError):
        repo.download_file(bad_hash_file, tmp_path)
    assert not (tmp_path / "tampered.jar").exists()

    # Untrusted host must fail
    untrusted_file = RepoFile(
        url="https://evil.example.com/sodium.jar",
        filename="sodium2.jar",
        sha512=expected_sha512,
    )
    with pytest.raises(UntrustedDownloadError):
        repo.download_file(untrusted_file, tmp_path)


def test_rate_limit_retry_and_api_failures() -> None:
    calls = {"count": 0}

    def retry_then_ok(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] < 2:
            return httpx.Response(429, headers={"X-Ratelimit-Reset": "0.1"})
        return httpx.Response(200, json={"id": "P7dR8mSH", "slug": "fabric-api", "title": "Fabric API"})

    repo = _build_mock_repo(retry_then_ok, max_retries=3)
    proj = repo.get_project("P7dR8mSH")
    assert proj.title == "Fabric API"
    assert calls["count"] == 2

    # Persistent 429 raises RateLimitError
    repo_rl = _build_mock_repo(lambda req: httpx.Response(429), max_retries=2)
    with pytest.raises(RateLimitError):
        repo_rl.get_project("anything")

    # 404 raises NotFoundError
    repo_404 = _build_mock_repo(lambda req: httpx.Response(404))
    with pytest.raises(NotFoundError):
        repo_404.get_project("missing")

    # Connection error raises NetworkError
    def fail_conn(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    repo_net = _build_mock_repo(fail_conn, max_retries=2)
    with pytest.raises(NetworkError):
        repo_net.search_mods("sodium")


def test_batch_hash_lookup_and_update_endpoint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if request.url.path == "/v2/version_files":
            assert body["algorithm"] == "sha512"
            return httpx.Response(
                200,
                json={
                    "hash1": {
                        "id": "v1",
                        "project_id": "proj1",
                        "name": "v1.0.0",
                        "version_number": "1.0.0",
                        "game_versions": ["1.20.1"],
                        "loaders": ["fabric"],
                        "files": [],
                        "dependencies": [],
                    }
                },
            )
        if request.url.path == "/v2/version_files/update":
            return httpx.Response(
                200,
                json={
                    "hash1": {
                        "id": "v2",
                        "project_id": "proj1",
                        "name": "v1.1.0",
                        "version_number": "1.1.0",
                        "game_versions": ["1.20.1"],
                        "loaders": ["fabric"],
                        "files": [],
                        "dependencies": [],
                    }
                },
            )
        return httpx.Response(404)

    repo = _build_mock_repo(handler)
    found = repo.get_versions_by_hashes(["hash1"])
    assert found["hash1"].version_id == "v1"

    updates = repo.get_latest_updates_by_hashes(
        ["hash1"], loaders=["fabric"], game_versions=["1.20.1"]
    )
    assert updates["hash1"].version_id == "v2"


def test_gallery_parsing_and_trusted_preview_image_fetch() -> None:
    calls = {"img": 0}
    sample_png = b"\x89PNG\r\n\x1a\nfake-image"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/search":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "project_id": "AANobbMI",
                            "slug": "sodium",
                            "title": "Sodium",
                            "icon_url": "https://cdn.modrinth.com/data/AANobbMI/icon.png",
                            "featured_gallery": "https://cdn.modrinth.com/data/AANobbMI/images/feat.webp",
                            "gallery": [
                                "https://cdn.modrinth.com/data/AANobbMI/images/img1.webp",
                                "https://cdn.modrinth.com/data/AANobbMI/images/feat.webp",
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/v2/project/AANobbMI":
            return httpx.Response(
                200,
                json={
                    "id": "AANobbMI",
                    "slug": "sodium",
                    "title": "Sodium",
                    "gallery": [
                        {"url": "https://cdn.modrinth.com/data/AANobbMI/images/a.png", "featured": False},
                        {"url": "https://cdn.modrinth.com/data/AANobbMI/images/b.png", "featured": True},
                    ],
                },
            )
        if str(request.url) == "https://cdn.modrinth.com/data/AANobbMI/images/feat.webp":
            calls["img"] += 1
            return httpx.Response(200, content=sample_png)
        return httpx.Response(404)

    repo = _build_mock_repo(handler)
    hits = repo.search_mods("sodium")
    assert hits[0].gallery_urls == [
        "https://cdn.modrinth.com/data/AANobbMI/images/feat.webp",
        "https://cdn.modrinth.com/data/AANobbMI/images/img1.webp",
    ]

    full = repo.get_project("AANobbMI")
    assert full.gallery_urls == [
        "https://cdn.modrinth.com/data/AANobbMI/images/b.png",
        "https://cdn.modrinth.com/data/AANobbMI/images/a.png",
    ]

    # Trusted CDN fetch is cached on second call
    img1 = repo.fetch_image_bytes("https://cdn.modrinth.com/data/AANobbMI/images/feat.webp")
    img2 = repo.fetch_image_bytes("https://cdn.modrinth.com/data/AANobbMI/images/feat.webp")
    assert img1 == sample_png and img2 == sample_png
    assert calls["img"] == 1

    # Untrusted host is safely rejected without network request
    assert repo.fetch_image_bytes("https://evil.example.com/tracker.png") is None

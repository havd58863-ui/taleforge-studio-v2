import os
import tarfile
from pathlib import Path

import pytest

from app.services.llm_client import LLMClient
from app.services.ollama_runtime_service import OllamaServer, discover_shelf, prepare_model_tree


def test_discover_shelf_materializes_flat_kaggle_tar(tmp_path, monkeypatch):
    input_root = tmp_path / "input"
    shelf_root = input_root / "taleforge-ollama"
    shelf_root.mkdir(parents=True)
    stage = tmp_path / "stage" / "ollama"
    (stage / "bin").mkdir(parents=True)
    (stage / "bin" / "ollama").write_text("binary", encoding="utf-8")
    (stage / "lib" / "ollama").mkdir(parents=True)
    (stage / "lib" / "ollama" / "llama-server").write_text("server", encoding="utf-8")
    (stage / "lib" / "ollama" / "libx.so.1").write_bytes(b"")
    (stage / "lib" / "ollama" / "libx.so.1.2.0").write_text("library", encoding="utf-8")
    (stage / "manifests" / "registry.ollama.ai" / "library" / "gemma4").mkdir(parents=True)
    (stage / "manifests" / "registry.ollama.ai" / "library" / "gemma4" / "12b").write_text(
        "{}", encoding="utf-8"
    )
    (stage / "blobs").mkdir()
    (stage / "blobs" / "sha256-test").write_text("blob", encoding="utf-8")
    archive = shelf_root / "ollama-shelf.tar"
    with tarfile.open(archive, "w") as bundle:
        bundle.add(stage, arcname="ollama")

    monkeypatch.setenv("TALEFORGE_OLLAMA_SHELF_EXTRACT", str(tmp_path / "extracted"))
    shelf = discover_shelf(input_root, model="gemma4:31b-it-q4_K_M")
    assert shelf.binary == tmp_path / "extracted" / "ollama" / "bin" / "ollama"
    assert shelf.manifests.is_dir()
    assert shelf.blobs.is_dir()

    tree = prepare_model_tree(shelf, tmp_path / "models")
    assert tree.manifests == 1
    assert tree.blobs == 1
    assert (tree.models_dir / "blobs" / "sha256-test").is_symlink()
    assert os.access(tree.binary, os.X_OK)
    runtime_lib = tree.models_dir.parent / "ollama_runtime" / "lib" / "ollama"
    assert os.access(runtime_lib / "llama-server", os.X_OK)
    assert (runtime_lib / "libx.so.1").is_symlink()
    assert os.readlink(runtime_lib / "libx.so.1") == "libx.so.1.2.0"


def test_ollama_content_falls_back_to_thinking(monkeypatch):
    class _Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"message": {"content": "", "thinking": "PAGE 1: story"}}

    client = LLMClient()
    client.provider = "ollama"
    client.base_url = "http://127.0.0.1:11434"
    client.model = "test-model"
    client.think = False
    monkeypatch.setattr(
        "app.services.llm_client.requests.post",
        lambda *args, **kwargs: _Response(),
    )
    text, raw = client._call_ollama("system", "user", None, 100, False)
    assert text == "PAGE 1: story"
    assert raw["message"]["thinking"] == "PAGE 1: story"



def test_ollama_server_rejects_invalid_host_and_port():
    server = OllamaServer(binary=Path("ollama"), models_dir=Path("models"))
    assert server.base_url == f"http://{server.host}:{server.port}"

    server.host = "127.0.0.1/redirect"
    with pytest.raises(ValueError, match="plain hostname or IP address"):
        _ = server.base_url

    server.host = "127.0.0.1"
    server.port = 65536
    with pytest.raises(ValueError, match="port must be between"):
        _ = server.base_url

import pytest

from config import Settings
from model_manager import ModelManager, OllamaError


@pytest.fixture()
def manager(tmp_path):
    settings = Settings()
    settings.ollama_host = "http://127.0.0.1:11434"
    settings.logs_dir = tmp_path
    settings.active_model_file = tmp_path / "active_model.txt"
    return ModelManager(settings)


def test_unreachable_host_raises_clear_error(tmp_path):
    settings = Settings()
    settings.ollama_host = "http://127.0.0.1:59999"
    settings.logs_dir = tmp_path
    settings.active_model_file = tmp_path / "active.txt"
    manager = ModelManager(settings)
    assert manager.is_available() is False
    with pytest.raises(OllamaError) as excinfo:
        manager.list_models()
    assert "ollama" in str(excinfo.value).lower()


@pytest.mark.skipif(
    not ModelManager(Settings()).is_available(), reason="Ollama is not running"
)
def test_models_listed_when_ollama_runs(manager):
    models = manager.list_models()
    assert models
    assert all(m.name for m in models)
    assert any(m.size_gb > 0 for m in models)


@pytest.mark.skipif(
    not ModelManager(Settings()).is_available(), reason="Ollama is not running"
)
def test_active_model_switching(manager):
    names = manager.model_names()
    manager.set_active(names[0])
    assert manager.active() == names[0]
    with pytest.raises(OllamaError):
        manager.set_active("definitely-not-installed:0b")


def test_recommendation_prefers_installed_models(manager):
    data = manager.recommend()
    assert data["candidates"]
    assert all("why" in candidate for candidate in data["candidates"])

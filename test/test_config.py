"""Testes da configuração, sem servidor GLPI ou chave de modelo."""

import pytest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src.config import PROJECT_ROOT, load_settings


def test_load_settings_from_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # a raiz deve continuar sendo a do projeto
    monkeypatch.setenv("GLPI_BASE_URL_V1", "http://localhost:8080/api.php/")
    monkeypatch.setenv("GLPI_BASE_URL_V2", "http://localhost:8080/api.php/v2/")
    monkeypatch.setenv("GLPI_CLIENT_ID", "client-test")
    monkeypatch.setenv("GLPI_CLIENT_SECRET", "secret-test")
    monkeypatch.setenv("APP_TIMEZONE", "America/Fortaleza")
    settings = load_settings(require_glpi=True)
    assert settings.project_root == PROJECT_ROOT
    assert settings.glpi_base_url_v1 == "http://localhost:8080/api.php"
    assert settings.glpi_base_url_v2 == "http://localhost:8080/api.php/v2"
    assert settings.glpi_client_id == "client-test"
    assert settings.app_timezone == "America/Fortaleza"
    assert settings.timezone.key == "America/Fortaleza"


def test_missing_required_glpi_config(monkeypatch):
    for name in ("GLPI_CLIENT_ID", "GLPI_CLIENT_SECRET", "GLPI_BASE_URL_V1", "GLPI_BASE_URL_V2"):
        monkeypatch.setenv(name, "")  # não permite fallback para .env local
    monkeypatch.setenv("APP_TIMEZONE", "America/Fortaleza")
    with pytest.raises(ValueError, match="GLPI_CLIENT_ID"):
        load_settings(require_glpi=True)


def test_invalid_timezone(monkeypatch):
    monkeypatch.setenv("APP_TIMEZONE", "Not/A_Real_Timezone")
    with pytest.raises(ValueError, match="APP_TIMEZONE inválido"):
        load_settings()



def test_gemini_settings_are_configurable(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.1-flash-lite-custom")
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", "12")
    monkeypatch.setenv("RAG_MAX_PROMPT_TOKENS", "4096")
    settings = load_settings()
    assert settings.gemini_api_key == "test-key"
    assert settings.gemini_model == "gemini-3.1-flash-lite-custom"
    assert settings.gemini_timeout_seconds == 12
    assert settings.rag_max_prompt_tokens == 4096


@pytest.mark.parametrize("path", ["data/fin04-demo.sqlite3", "/tmp/fin04-explicit.sqlite3", ""])
def test_state_path_is_opt_in_and_independent_of_working_directory(monkeypatch, tmp_path, path):
    import os
    import subprocess
    monkeypatch.setenv("CHAT_STATE_FILE", path)
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    result = subprocess.run([sys.executable, "-c", "from src.config import STATE_FILE; print(STATE_FILE)"],
                            cwd=tmp_path, env=env, text=True, capture_output=True, check=True)
    expected = (ROOT / path).resolve() if path else ROOT / "data/agent_state.sqlite3"
    assert Path(result.stdout.strip()) == expected
    assert not (tmp_path / "data").exists()

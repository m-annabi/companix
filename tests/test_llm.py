from __future__ import annotations

import socket

import pytest

from companix.config import OllamaConfig
from companix.llm import LlmError, LlmUnavailable, OllamaClient
from companix.models import AnalyseCourrier, ArbitrageDecoupage
from fake_ollama import FakeOllama


@pytest.fixture
def server():
    with FakeOllama() as fake:
        yield fake


def client_for(server: FakeOllama, **extra) -> OllamaClient:
    return OllamaClient(OllamaConfig(url=server.url, timeout_s=5, **extra))


def test_status_when_ready(server):
    status = client_for(server).status()
    assert status["reachable"] and status["model_present"] and status["version"] == "0.0-test"


def test_status_when_model_is_missing(server):
    status = client_for(server, model="absent:1b").status()
    assert status["reachable"] and not status["model_present"]
    assert "ollama pull absent:1b" in status["error"]


def test_status_when_server_is_down():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    client = OllamaClient(OllamaConfig(url=f"http://127.0.0.1:{port}", timeout_s=2))
    status = client.status()
    assert not status["reachable"] and "injoignable" in status["error"]
    with pytest.raises(LlmUnavailable):
        client.chat_text("s", "u")


def test_disabled_client_never_calls_the_server(server):
    client = client_for(server, enabled=False)
    assert not client.available()
    with pytest.raises(LlmUnavailable):
        client.chat_text("s", "u")
    assert server.requests == []


def test_structured_request_carries_schema_options_and_images(server):
    client = client_for(server, num_ctx=8192, seed=7)
    answer = client.chat_json(
        "On te montre deux pages", "A puis B", ArbitrageDecoupage, images=[b"\xff\xd8jpeg"]
    )
    assert answer.nouveau_courrier is False and answer.confiance == 0.9
    (request,) = server.requests
    assert request["stream"] is False and request["think"] is False
    assert request["options"] == {"temperature": 0, "seed": 7, "num_ctx": 8192, "num_predict": 2048}
    assert request["format"]["required"] == ["nouveau_courrier", "confiance", "raison"]
    assert "$ref" not in str(request["format"])
    assert request["messages"][1]["images"] == ["/9hqcGVn"]  # base64 de l'image envoyée


def test_out_of_schema_answer_is_retried_once(server):
    server.invalid_json_once = True
    answer = client_for(server).chat_json(
        "Tu es l'assistant administratif", "Facture 2026-1042", AnalyseCourrier
    )
    assert answer.type_document == "facture" and len(server.requests) == 2


def test_truncated_answer_is_an_error_not_a_guess(server):
    server.truncate = True
    with pytest.raises(LlmError, match="tronquée"):
        client_for(server).chat_json("On te montre deux pages", "A puis B", ArbitrageDecoupage)
    assert server.requests[1]["options"]["num_predict"] > server.requests[0]["options"]["num_predict"]


def test_http_error_and_missing_model(server):
    server.fail_status = 500
    with pytest.raises(LlmError, match="500"):
        client_for(server).chat_text("s", "u")
    server.fail_status = None
    with pytest.raises(LlmUnavailable, match="absent"):
        client_for(server, model="absent:1b").chat_text("s", "u")


def test_server_without_think_option_gets_a_second_request(server):
    server.reject_think = True
    assert client_for(server).chat_text("Réponds en un mot.", "Capitale ?") == "Berne"
    assert "think" in server.requests[0] and "think" not in server.requests[1]

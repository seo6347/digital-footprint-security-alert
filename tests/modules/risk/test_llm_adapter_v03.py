"""Offline tests for the FactChat adapter."""

import json

from unittest.mock import Mock

import pytest

import dfsa.modules.risk.llm_adapter_v03 as adapter_module

from dfsa.modules.risk.llm_adapter_v03 import (
    FactChatConfig,
    FactChatAdapter,
    LLMConfigurationError,
    LLMAuthenticationError,
    LLMTimeoutError,
    LLMRequestError,
    LLMResponseError,
)

from dfsa.modules.risk.llm_contracts_v03 import (
    LLMRequest,
    LLMResponse,
)


@pytest.fixture
def config():
    return FactChatConfig(
        api_key="test-secret-key",
        model="claude-haiku-5-5",
    )


@pytest.fixture
def adapter(config):
    return FactChatAdapter(config)


@pytest.fixture
def llm_request():
    return LLMRequest(
        items=[
            {
                "output_id": "awareness_R05",
                "output_type": "awareness",
                "facts": [
                    {
                        "fact_ref": "F1",
                        "kind": "claim",
                        "category": "interest",
                    }
                ],
                "rule_output": {
                    "title": "Research Information",
                    "explanation": "Review research interests.",
                    "safety_checks": [
                        "Review public information."
                    ],
                },
            }
        ]
    )


@pytest.fixture
def valid_output():
    return {
        "items": [
            {
                "output_id": "awareness_R05",
                "output_type": "awareness",
                "title": "연구 정보 점검",
                "explanation": "[[F1]]의 공개 범위를 확인하세요.",
                "safety_checks": [
                    "공개 정보를 점검하세요."
                ],
                "fact_refs": ["F1"],
            }
        ]
    }


@pytest.fixture
def mock_connection(monkeypatch):

    connection = Mock()

    factory = Mock(
        return_value=connection,
    )

    monkeypatch.setattr(
        adapter_module.http.client,
        "HTTPSConnection",
        factory,
    )

    return connection, factory


def prepare_response(
    connection,
    body,
    status=200,
):
    response = Mock()
    response.status = status
    response.read.return_value = body

    connection.getresponse.return_value = response

    return response


def completion_body(
    output,
    finish_reason="stop",
):
    return json.dumps({
        "choices": [
            {
                "finish_reason": finish_reason,
                "message": {
                    "content": json.dumps(
                        output,
                        ensure_ascii=False,
                    ),
                },
            }
        ]
    }).encode("utf-8")


def test_default_model():
    config = FactChatConfig(
        api_key="test-key",
    )

    assert config.model == "claude-haiku-5-5"


def test_missing_key():
    with pytest.raises(LLMConfigurationError):
        FactChatConfig(api_key="")


def test_missing_model():
    with pytest.raises(LLMConfigurationError):
        FactChatConfig(
            api_key="test-key",
            model="",
        )


@pytest.mark.parametrize(
    "timeout",
    [0, -1, 121],
)
def test_invalid_timeout(timeout):
    with pytest.raises(LLMConfigurationError):
        FactChatConfig(
            api_key="test-key",
            timeout=timeout,
        )


@pytest.mark.parametrize(
    "max_tokens",
    [0, -1, 16385],
)
def test_invalid_token_limit(max_tokens):
    with pytest.raises(LLMConfigurationError):
        FactChatConfig(
            api_key="test-key",
            max_tokens=max_tokens,
        )


def test_key_not_exposed(config):
    assert "test-secret-key" not in repr(config)


def test_environment_configuration(monkeypatch):
    monkeypatch.setenv(
        "DFSA_C_FACTCHAT_API_KEY",
        "test-key",
    )

    monkeypatch.setenv(
        "DFSA_C_FACTCHAT_MODEL",
        "gpt-5.4-mini",
    )

    config = FactChatConfig.from_env()

    assert config.api_key == "test-key"
    assert config.model == "gpt-5.4-mini"


def test_missing_environment_key(monkeypatch):
    monkeypatch.delenv(
        "DFSA_C_FACTCHAT_API_KEY",
        raising=False,
    )

    with pytest.raises(LLMConfigurationError):
        FactChatConfig.from_env()


def test_successful_generation(
    adapter,
    llm_request,
    valid_output,
    mock_connection,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        completion_body(valid_output),
    )

    result = adapter.generate(
        llm_request,
        "Return valid JSON.",
    )

    assert isinstance(result, LLMResponse)

    assert (
        result.items[0].output_id
        == "awareness_R05"
    )

    assert result.items[0].fact_refs == ["F1"]


def test_request_endpoint(
    adapter,
    llm_request,
    valid_output,
    mock_connection,
):
    connection, factory = mock_connection

    prepare_response(
        connection,
        completion_body(valid_output),
    )

    adapter.generate(
        llm_request,
        "Return JSON.",
    )

    factory.assert_called_once_with(
        "factchat-cloud.mindlogic.ai",
        timeout=30,
    )

    args = connection.request.call_args.args

    assert args[0] == "POST"

    assert args[1] == (
        "/v1/gateway/chat/completions/"
    )


def test_request_payload(
    adapter,
    llm_request,
    valid_output,
    mock_connection,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        completion_body(valid_output),
    )

    adapter.generate(
        llm_request,
        "Return JSON.",
    )

    kwargs = connection.request.call_args.kwargs

    body = json.loads(kwargs["body"])

    assert body["model"] == "claude-haiku-5-5"

    assert body["stream"] is False

    assert body["max_tokens"] == 8192

    assert body["messages"][0]["role"] == "system"

    assert body["messages"][1]["role"] == "user"

    assert (
        kwargs["headers"]["Authorization"]
        == "Bearer test-secret-key"
    )


@pytest.mark.parametrize(
    "status",
    [401, 403],
)
def test_authentication_failure(
    adapter,
    llm_request,
    mock_connection,
    status,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        b"Authentication failed",
        status=status,
    )

    with pytest.raises(LLMAuthenticationError):
        adapter.generate(
            llm_request,
            "Return JSON.",
        )

    connection.close.assert_called_once()


@pytest.mark.parametrize(
    "status",
    [400, 429, 500, 503],
)
def test_http_failure(
    adapter,
    llm_request,
    mock_connection,
    status,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        b"API failure",
        status=status,
    )

    with pytest.raises(LLMRequestError):
        adapter.generate(
            llm_request,
            "Return JSON.",
        )


def test_timeout(
    adapter,
    llm_request,
    mock_connection,
):
    connection, _ = mock_connection

    connection.request.side_effect = TimeoutError()

    with pytest.raises(LLMTimeoutError):
        adapter.generate(
            llm_request,
            "Return JSON.",
        )

    connection.close.assert_called_once()


def test_connection_failure(
    adapter,
    llm_request,
    mock_connection,
):
    connection, _ = mock_connection

    connection.request.side_effect = OSError()

    with pytest.raises(LLMRequestError):
        adapter.generate(
            llm_request,
            "Return JSON.",
        )


def test_invalid_api_json(
    adapter,
    llm_request,
    mock_connection,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        b"not JSON",
    )

    with pytest.raises(LLMResponseError):
        adapter.generate(
            llm_request,
            "Return JSON.",
        )


def test_missing_choices(
    adapter,
    llm_request,
    mock_connection,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        b"{}",
    )

    with pytest.raises(LLMResponseError):
        adapter.generate(
            llm_request,
            "Return JSON.",
        )


def test_incomplete_generation(
    adapter,
    llm_request,
    valid_output,
    mock_connection,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        completion_body(
            valid_output,
            finish_reason="length",
        ),
    )

    with pytest.raises(LLMResponseError):
        adapter.generate(
            llm_request,
            "Return JSON.",
        )


def test_invalid_output_contract(
    adapter,
    llm_request,
    mock_connection,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        completion_body({
            "items": [],
        }),
    )

    with pytest.raises(LLMResponseError):
        adapter.generate(
            llm_request,
            "Return JSON.",
        )


def test_response_size_limit(
    adapter,
    llm_request,
    mock_connection,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        b"x" * (
            adapter_module.MAX_RESPONSE_BYTES + 1
        ),
    )

    with pytest.raises(LLMResponseError):
        adapter.generate(
            llm_request,
            "Return JSON.",
        )


def test_empty_prompt(
    adapter,
    llm_request,
    mock_connection,
):
    connection, factory = mock_connection

    with pytest.raises(LLMConfigurationError):
        adapter.generate(
            llm_request,
            "",
        )

    factory.assert_not_called()
    connection.request.assert_not_called()


def test_error_sanitization(
    adapter,
    llm_request,
    mock_connection,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        b"Sensitive response: test-secret-key",
        status=500,
    )

    with pytest.raises(LLMRequestError) as error:
        adapter.generate(
            llm_request,
            "Return JSON.",
        )

    assert "test-secret-key" not in str(error.value)

    assert "Sensitive response" not in str(error.value)


def test_connection_closed_on_success(
    adapter,
    llm_request,
    valid_output,
    mock_connection,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        completion_body(valid_output),
    )

    adapter.generate(
        llm_request,
        "Return JSON.",
    )

    connection.close.assert_called_once()


def test_request_not_modified(
    adapter,
    llm_request,
    valid_output,
    mock_connection,
):
    connection, _ = mock_connection

    prepare_response(
        connection,
        completion_body(valid_output),
    )

    before = llm_request.model_dump()

    adapter.generate(
        llm_request,
        "Return JSON.",
    )

    assert llm_request.model_dump() == before

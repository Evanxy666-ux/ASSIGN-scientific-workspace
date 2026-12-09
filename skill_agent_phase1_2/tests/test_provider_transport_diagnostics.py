"""Transport diagnostics store no input, network address, headers or provider body."""
from unittest.mock import MagicMock
import httpx
import pytest
from skill_agent_phase1_2.providers.openai_compatible import HttpxOpenAITransport, TransportUnknown

@pytest.mark.parametrize("failure, expected", [
    (httpx.ConnectError("sensitive diagnostic"), {"category":"CONNECT_ERROR"}),
    (httpx.ReadTimeout("sensitive diagnostic"), {"category":"READ_TIMEOUT"}),
    (httpx.Response(503, text="sensitive response"), {"category":"HTTP_STATUS","http_status":503}),
    (httpx.Response(200, text="sensitive response"), {"category":"INVALID_RESPONSE_JSON","http_status":200}),
])
def test_uncertain_transport_has_only_allowlisted_diagnostics(monkeypatch, failure, expected):
    client = MagicMock()
    if isinstance(failure, Exception):
        client.post.side_effect = failure
    else:
        client.post.return_value = failure
    wrapped = MagicMock()
    wrapped.__enter__.return_value = client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: wrapped)
    with pytest.raises(TransportUnknown) as captured:
        HttpxOpenAITransport(lambda ref: "synthetic").send(endpoint="https://test.invalid", credential_reference="fixture",
            body={}, request_id="synthetic-request", timeout_seconds=5)
    assert captured.value.diagnostic == expected
    assert str(captured.value) == "PROVIDER_CALL_UNCONFIRMED"
    assert client.post.call_count == 1

import json
from unittest.mock import patch

import pytest
import requests
import websocket

import chromedevtools
from chromedevtools import DevToolsUnreachableException, is_page_responsive, read_port

URL = "https://dashboard.example.test"


def page(url: str, name: str) -> dict[str, str]:
    return {"type": "page", "url": url, "webSocketDebuggerUrl": f"ws://{name}"}


@pytest.fixture
def targets():
    """Replaces the target list DevTools returns via HTTP."""
    with patch("requests.Session.get") as get:
        get.return_value.json.return_value = [page(f"{URL}/#/", "dashboard")]
        yield get


@pytest.fixture
def connection():
    with patch("websocket.create_connection") as create:
        create.return_value.create = create
        yield create.return_value


class TestReadPort:
    def test_reads_first_line(self, tmp_path):
        port_file = tmp_path / "DevToolsActivePort"
        port_file.write_text("41234\n/devtools/browser/some-id")
        assert read_port(port_file) == 41234

    @pytest.mark.parametrize("content", [None, "", "abc\n"])
    def test_missing_or_incomplete_file(self, tmp_path, content):
        port_file = tmp_path / "DevToolsActivePort"
        if content is not None:
            port_file.write_text(content)
        with pytest.raises(DevToolsUnreachableException):
            read_port(port_file)


class TestIsPageResponsive:
    def test_page_answers(self, targets, connection):
        connection.recv.side_effect = [
            json.dumps({"method": "Some.event"}),
            json.dumps({"id": 1, "result": {}}),
        ]
        assert is_page_responsive(1234, URL, 5) is True
        assert targets.call_args.args[0] == "http://127.0.0.1:1234/json/list"
        connection.close.assert_called_once()

    def test_prefers_the_dashboard_page(self, targets, connection):
        targets.return_value.json.return_value = [
            {"type": "service_worker", "url": URL, "webSocketDebuggerUrl": "ws://worker"},
            page("about:blank", "other"),
            page(f"{URL}/#/", "dashboard"),
        ]
        connection.recv.return_value = json.dumps({"id": 1, "result": {}})
        is_page_responsive(1234, URL, 5)
        assert connection.create.call_args.args[0] == "ws://dashboard"

    @pytest.mark.parametrize(
        "message", [{"method": "Inspector.targetCrashed"}, {"id": 1, "error": {"code": -32000}}]
    )
    def test_crash_or_error_message(self, targets, connection, message):
        connection.recv.return_value = json.dumps(message)
        assert is_page_responsive(1234, URL, 5) is False

    def test_no_answer_in_time(self, targets, connection):
        connection.recv.side_effect = websocket.WebSocketTimeoutException
        assert is_page_responsive(1234, URL, 5) is False
        connection.close.assert_called_once()

    def test_other_messages_do_not_extend_the_timeout(self, targets, connection):
        connection.recv.return_value = json.dumps({"method": "Some.event"})
        with patch.object(chromedevtools.time, "monotonic", side_effect=[0, 1, 6]):
            assert is_page_responsive(1234, URL, 5) is False

    def test_connection_refused(self, targets):
        with patch("websocket.create_connection", side_effect=ConnectionRefusedError):
            assert is_page_responsive(1234, URL, 5) is False

    def test_no_open_page(self, targets):
        targets.return_value.json.return_value = []
        assert is_page_responsive(1234, URL, 5) is False

    def test_browser_does_not_answer(self, targets):
        targets.side_effect = requests.exceptions.ConnectionError
        with pytest.raises(DevToolsUnreachableException):
            is_page_responsive(1234, URL, 5)


def test_is_available(monkeypatch):
    assert chromedevtools.is_available() is True
    monkeypatch.setattr(chromedevtools, "websocket", None)
    assert chromedevtools.is_available() is False

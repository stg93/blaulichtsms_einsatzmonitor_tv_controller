import json
import logging
import time
from pathlib import Path

import requests

try:
    import websocket
except ImportError:  # checked by is_available(), the page is not monitored without it
    websocket = None

logger = logging.getLogger(__name__)


class DevToolsUnreachableException(Exception):
    """Raised if the DevTools endpoint of the browser does not answer."""


def is_available() -> bool:
    """Checks if the websocket-client library, required to talk to the page, is installed.

    :return: True if pages can be checked, False otherwise
    """
    return websocket is not None


def read_port(port_file: Path) -> int:
    """Reads the port Chromium chose for DevTools.

    :param port_file: The ``DevToolsActivePort`` file in the Chromium user data directory
    :return: The port on localhost
    :raises DevToolsUnreachableException: If the file is missing or incomplete
    """
    try:
        return int(port_file.read_text().splitlines()[0])
    except (OSError, ValueError, IndexError) as e:
        raise DevToolsUnreachableException(f"No DevTools port in {port_file}") from e


def is_page_responsive(port: int, url_prefix: str, timeout: float) -> bool:
    """Checks if the page executes JavaScript, which a crashed or frozen page does not.

    :param port: The DevTools port on localhost
    :param url_prefix: Selects the page to check, falls back to the first page
    :param timeout: Seconds to wait for each step of the check
    :return: True if the page answers in time, False otherwise
    :raises DevToolsUnreachableException: If the browser itself does not answer
    """
    websocket_url = _find_page(port, url_prefix, timeout)
    if websocket_url is None:
        logger.warning("The browser has no open page")
        return False
    return _evaluate(websocket_url, timeout)


def _find_page(port: int, url_prefix: str, timeout: float) -> str | None:
    """Finds the WebSocket URL of the page to check.

    :param port: The DevTools port on localhost
    :param url_prefix: The start of the URL of the preferred page
    :param timeout: Seconds to wait for the response
    :return: The WebSocket URL, or None if there is no page
    :raises DevToolsUnreachableException: If the browser does not answer
    """
    try:
        with requests.Session() as session:
            session.trust_env = False  # never send localhost requests to a proxy
            response = session.get(f"http://127.0.0.1:{port}/json/list", timeout=timeout)
            response.raise_for_status()
            targets = response.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        raise DevToolsUnreachableException("DevTools does not answer") from e

    pages = [t for t in targets if t.get("type") == "page" and "webSocketDebuggerUrl" in t]
    pages.sort(key=lambda page: not page.get("url", "").startswith(url_prefix))
    return pages[0]["webSocketDebuggerUrl"] if pages else None


def _evaluate(websocket_url: str, timeout: float) -> bool:
    """Evaluates a trivial expression in the page.

    :param websocket_url: The WebSocket URL of the page
    :param timeout: Seconds to wait for the connection and for the result
    :return: True if the page returned a result in time, False otherwise
    """
    connection = None
    try:
        # Chromium rejects connections with an unknown Origin header
        connection = websocket.create_connection(
            websocket_url, timeout=timeout, suppress_origin=True
        )
        connection.send(
            json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": "1"}})
        )
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            connection.settimeout(remaining)
            message = json.loads(connection.recv())
            if message.get("method") == "Inspector.targetCrashed":
                return False
            if message.get("id") == 1:
                return "result" in message
        return False
    except (websocket.WebSocketException, OSError, ValueError) as e:
        logger.debug("The page does not answer: %s", e)
        return False
    finally:
        if connection is not None:
            connection.close(timeout=1)

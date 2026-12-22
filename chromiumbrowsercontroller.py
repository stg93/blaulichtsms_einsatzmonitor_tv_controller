import fileinput
import logging
import shutil
import subprocess
from enum import Enum
from pathlib import Path

import chromedevtools

CHROMIUM_EXECUTABLES = ["chromium-browser", "chromium"]
DEFAULT_DASHBOARD_URL = "https://v4.dashboard.prod.blaulichtsms.net"

PAGE_CHECK_TIMEOUT = 5  # seconds to wait for an answer of the page
MAX_FAILED_PAGE_CHECKS = 3  # consecutive failures, tolerates a slow start or a short freeze
TERMINATE_TIMEOUT = 10  # seconds until a browser that does not exit is killed


class PageStatus(Enum):
    """The result of checking the dashboard page."""

    OK = "ok"
    PENDING = "pending"  # no answer, but not often enough to call it a crash
    CRASHED = "crashed"


def find_chromium_executable() -> str:
    """Finds the Chromium executable in the PATH.

    :return: The path of the first executable found in :CHROMIUM_EXECUTABLES:
    :raises FileNotFoundError: If no Chromium executable is installed
    """
    for executable in CHROMIUM_EXECUTABLES:
        path = shutil.which(executable)
        if path:
            return path
    raise FileNotFoundError("Chromium not found, tried: " + ", ".join(CHROMIUM_EXECUTABLES))


class ChromiumBrowserController:
    """Handles Chromium browser instances to show the
    blaulichtSMS Einsatzmonitor dashboard.
    """

    def __init__(self, session_id: str, dashboard_url: str = DEFAULT_DASHBOARD_URL) -> None:
        """Initializes the controller without starting the browser.

        :param session_id: The blaulichtSMS session token used to log in to the dashboard
        :param dashboard_url: The base URL of the dashboard
        """
        self.logger = logging.getLogger(__name__)
        self.dashboard_url = dashboard_url.rstrip("/")
        self._session_id = session_id
        self._process: subprocess.Popen[bytes] | None = None
        # Chromium only allows DevTools for a user data directory other than the default one
        self._user_data_dir = Path.home() / ".config" / "alarmmonitor-chromium"
        self._devtools_port_file = self._user_data_dir / "DevToolsActivePort"
        self._was_devtools_reachable = False
        self._failed_page_checks = 0

    def start(self) -> None:
        """Starts Chromium in kiosk mode on display :0 showing the dashboard."""
        self._delete_crash_exit()
        self._devtools_port_file.unlink(missing_ok=True)
        self._process = subprocess.Popen(
            [
                find_chromium_executable(),
                "--display=:0",
                "--noerrdialogs",
                "--disable-session-restore",
                "--disable-session-crashed-bubble",
                "--disable-infobars",
                "--no-first-run",
                "--no-default-browser-check",
                f"--user-data-dir={self._user_data_dir}",
                # only listens on localhost, Chromium writes the chosen port to DevToolsActivePort
                "--remote-debugging-port=0",
                "--kiosk",
                f"{self.dashboard_url}/#/login?token={self._session_id}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.logger.info("Started browser")

    def is_alive(self) -> bool:
        """Checks if the browser process is still running.

        :return: True if the browser is running, False otherwise
        """
        return self._process.poll() is None

    def check_page(self) -> PageStatus:
        """Checks if the dashboard page still works.

        If a page crashes, Chromium shows an error page and its process keeps running,
        so :is_alive: does not notice it.

        If DevTools was never reachable, the page cannot be monitored. This is reported
        as OK, as restarting the browser would not help.

        :return: CRASHED after :MAX_FAILED_PAGE_CHECKS: consecutive failures
        """
        if not chromedevtools.is_available():
            if self._failed_page_checks == 0:
                self.logger.warning("websocket-client is missing, the page is not monitored")
                self._failed_page_checks = 1
            return PageStatus.OK

        try:
            port = chromedevtools.read_port(self._devtools_port_file)
            is_responsive = chromedevtools.is_page_responsive(
                port, self.dashboard_url, PAGE_CHECK_TIMEOUT
            )
            self._was_devtools_reachable = True
        except chromedevtools.DevToolsUnreachableException as e:
            self.logger.debug("DevTools is not reachable: %s", e)
            is_responsive = False

        if is_responsive:
            self._failed_page_checks = 0
            return PageStatus.OK

        self._failed_page_checks += 1
        if self._failed_page_checks < MAX_FAILED_PAGE_CHECKS:
            return PageStatus.PENDING
        if not self._was_devtools_reachable:
            if self._failed_page_checks == MAX_FAILED_PAGE_CHECKS:
                self.logger.warning("DevTools is not reachable, the page is not monitored")
            return PageStatus.OK
        return PageStatus.CRASHED

    def _delete_crash_exit(self) -> None:
        """If Chromium starts after an unexpected exit (e.g. the host chrashed),
        Chromium displays a notification asking if the user wants to restore the crashed session.

        This method removes this notification, as it is not wanted for the alarm monitor.
        """
        self.logger.debug("Delete crashed session flag")
        file_path = self._user_data_dir / "Default" / "Preferences"
        try:
            with fileinput.input(files=file_path, inplace=True) as file:
                for line in file:
                    replaced_line = line.replace('"exit_type":"Crashed"', '"exit_type":"Normal"')
                    print(replaced_line, end="")
        except FileNotFoundError:
            self.logger.debug(
                "Preferences file does not exist." + " No crashed session flag to delete."
            )

    def terminate(self) -> None:
        """Terminates the browser process and waits until it has exited.

        A new browser would otherwise hand over to the old one, as they share the user data.
        """
        self._process.terminate()
        try:
            self._process.wait(timeout=TERMINATE_TIMEOUT)
        except subprocess.TimeoutExpired:
            self.logger.warning("The browser does not exit. Killing it.")
            self._process.kill()
            self._process.wait()
        self.logger.info("Closed browser")

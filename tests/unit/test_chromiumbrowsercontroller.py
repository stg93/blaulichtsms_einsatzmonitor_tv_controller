import subprocess
from unittest.mock import MagicMock, patch

import pytest

import chromiumbrowsercontroller
from chromedevtools import DevToolsUnreachableException
from chromiumbrowsercontroller import (
    ChromiumBrowserController,
    PageStatus,
    find_chromium_executable,
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(chromiumbrowsercontroller.Path, "home", lambda: tmp_path)
    return tmp_path


class TestFindChromiumExecutable:
    def test_prefers_chromium_browser(self):
        with patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}"):
            assert find_chromium_executable() == "/usr/bin/chromium-browser"

    def test_falls_back_to_chromium(self):
        def which(name):
            return "/usr/bin/chromium" if name == "chromium" else None

        with patch("shutil.which", side_effect=which):
            assert find_chromium_executable() == "/usr/bin/chromium"

    def test_raises_if_not_installed(self):
        with patch("shutil.which", return_value=None), pytest.raises(FileNotFoundError):
            find_chromium_executable()


class TestChromiumBrowserController:
    def test_start_opens_dashboard_in_kiosk_mode(self, home):
        with (
            patch.object(
                chromiumbrowsercontroller, "find_chromium_executable", return_value="chromium"
            ),
            patch("subprocess.Popen") as popen,
        ):
            ChromiumBrowserController("token123").start()

        args = popen.call_args.args[0]
        assert args[0] == "chromium"
        assert "--kiosk" in args
        assert args[-1] == ("https://v4.dashboard.prod.blaulichtsms.net/#/login?token=token123")
        assert f"--user-data-dir={home}/.config/alarmmonitor-chromium" in args
        assert "--remote-debugging-port=0" in args
        assert popen.call_args.kwargs["stdout"] == subprocess.DEVNULL

    def test_start_uses_configured_url_and_removes_old_port(self, home):
        port_file = home / ".config" / "alarmmonitor-chromium" / "DevToolsActivePort"
        port_file.parent.mkdir(parents=True)
        port_file.write_text("1234\n")
        with (
            patch.object(
                chromiumbrowsercontroller, "find_chromium_executable", return_value="chromium"
            ),
            patch("subprocess.Popen") as popen,
        ):
            ChromiumBrowserController("abc", "https://example.test/").start()
        assert popen.call_args.args[0][-1] == "https://example.test/#/login?token=abc"
        assert not port_file.exists()

    def test_terminate_kills_a_hanging_browser(self, home):
        controller = ChromiumBrowserController("token")
        controller._process = MagicMock()
        controller._process.wait.side_effect = [subprocess.TimeoutExpired("chromium", 10), 0]
        controller.terminate()
        controller._process.kill.assert_called_once()
        assert controller._process.wait.call_count == 2

    def test_is_alive_and_terminate_use_the_process(self, home):
        controller = ChromiumBrowserController("token")
        with (
            patch.object(
                chromiumbrowsercontroller, "find_chromium_executable", return_value="chromium"
            ),
            patch("subprocess.Popen") as popen,
        ):
            controller.start()
        process = popen.return_value

        process.poll.return_value = None
        assert controller.is_alive() is True
        process.poll.return_value = 0
        assert controller.is_alive() is False

        controller.terminate()
        process.terminate.assert_called_once()
        process.wait.assert_called_once()
        process.kill.assert_not_called()

    def test_delete_crash_exit_resets_exit_type(self, home):
        preferences = home / ".config" / "alarmmonitor-chromium" / "Default" / "Preferences"
        preferences.parent.mkdir(parents=True)
        preferences.write_text('{"profile":{"exit_type":"Crashed","name":"x"}}\n')

        ChromiumBrowserController("token")._delete_crash_exit()

        assert preferences.read_text() == '{"profile":{"exit_type":"Normal","name":"x"}}\n'

    def test_delete_crash_exit_ignores_missing_preferences(self, home):
        ChromiumBrowserController("token")._delete_crash_exit()


class TestCheckPage:
    @pytest.fixture
    def controller(self, home):
        return ChromiumBrowserController("token")

    @pytest.fixture
    def responsive(self):
        """Mocks the answer of the page, DevTools itself is reachable."""
        with (
            patch("chromedevtools.read_port", return_value=1234),
            patch("chromedevtools.is_page_responsive", return_value=True) as responsive,
        ):
            yield responsive

    def test_ok(self, controller, responsive):
        assert controller.check_page() == PageStatus.OK

    def test_crashed_after_three_failures(self, controller, responsive):
        responsive.return_value = False
        statuses = [controller.check_page() for _ in range(3)]
        assert statuses == [PageStatus.PENDING, PageStatus.PENDING, PageStatus.CRASHED]

    def test_an_answer_resets_the_failures(self, controller, responsive):
        responsive.side_effect = [False, False, True, False, False]
        assert PageStatus.CRASHED not in [controller.check_page() for _ in range(5)]

    def test_crashed_if_devtools_stops_answering(self, controller, responsive):
        responsive.side_effect = [True] + [DevToolsUnreachableException] * 3
        assert [controller.check_page() for _ in range(4)][-1] == PageStatus.CRASHED

    def test_never_crashed_if_devtools_was_never_reachable(self, controller, caplog):
        statuses = [controller.check_page() for _ in range(5)]
        assert statuses == [PageStatus.PENDING] * 2 + [PageStatus.OK] * 3
        assert caplog.text.count("not monitored") == 1

    def test_ok_without_websocket_client(self, controller, caplog):
        with patch("chromedevtools.is_available", return_value=False):
            statuses = [controller.check_page() for _ in range(4)]
        assert statuses == [PageStatus.OK] * 4
        assert caplog.text.count("not monitored") == 1

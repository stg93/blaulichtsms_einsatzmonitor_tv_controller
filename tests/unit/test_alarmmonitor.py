from unittest.mock import MagicMock, patch

import pytest

import alarmmonitor
from alarmmonitor import AlarmMonitor
from chromiumbrowsercontroller import PageStatus


@pytest.fixture
def parts():
    parts = {
        "blaulichtsms_controller": MagicMock(),
        "hdmi_cec_controller": MagicMock(),
        "browser_controller": MagicMock(),
        "mail_sender": MagicMock(),
    }
    parts["browser_controller"].check_page.return_value = PageStatus.OK
    parts["browser_controller"].dashboard_url = "https://example.test"
    return parts


def make_monitor(parts, send_errors=True, send_starts=False) -> AlarmMonitor:
    return AlarmMonitor(30, send_errors, send_starts, **parts)


class TestRunHelper:
    def test_starts_browser_on_init(self, parts):
        make_monitor(parts)
        parts["browser_controller"].start.assert_called_once()

    def test_activates_source_on_alarm(self, parts):
        parts["blaulichtsms_controller"].is_alarm.return_value = True
        monitor = make_monitor(parts)
        monitor._run_helper()
        parts["hdmi_cec_controller"].activate_source.assert_called_once()
        parts["hdmi_cec_controller"].standby.assert_not_called()

    def test_standby_without_alarm(self, parts):
        parts["blaulichtsms_controller"].is_alarm.return_value = False
        monitor = make_monitor(parts)
        monitor._run_helper()
        parts["hdmi_cec_controller"].standby.assert_called_once()
        parts["hdmi_cec_controller"].activate_source.assert_not_called()

    def test_reschedules_itself(self, parts):
        monitor = make_monitor(parts)
        monitor._run_helper()
        (event,) = monitor.scheduler.queue
        assert event.action == monitor._run_helper


class TestCheckBrowserStatus:
    def test_restarts_crashed_browser_and_mails_once(self, parts):
        parts["browser_controller"].is_alive.return_value = False
        parts["blaulichtsms_controller"].get_session.return_value = "new-token"
        monitor = make_monitor(parts)

        with patch.object(alarmmonitor, "ChromiumBrowserController") as browser_class:
            browser_class.return_value.is_alive.return_value = False
            browser_class.return_value.dashboard_url = "https://example.test"
            monitor._check_browser_status()
            monitor._check_browser_status()

        browser_class.assert_called_with("new-token", "https://example.test")
        assert browser_class.return_value.start.call_count == 2
        parts["mail_sender"].send_message.assert_called_once()
        assert "crashed" in parts["mail_sender"].send_message.call_args.args[0]

    def test_mails_when_browser_runs_again(self, parts):
        parts["browser_controller"].is_alive.return_value = False
        monitor = make_monitor(parts)
        with patch.object(alarmmonitor, "ChromiumBrowserController") as browser_class:
            monitor._check_browser_status()
            browser_class.return_value.is_alive.return_value = True
            browser_class.return_value.check_page.return_value = PageStatus.PENDING
            monitor._check_browser_status()
            assert parts["mail_sender"].send_message.call_count == 1
            browser_class.return_value.check_page.return_value = PageStatus.OK
            monitor._check_browser_status()

        assert parts["mail_sender"].send_message.call_count == 2
        assert "resolved" in parts["mail_sender"].send_message.call_args.args[0]

    def test_restarts_browser_if_page_crashed(self, parts):
        old_browser = parts["browser_controller"]
        old_browser.check_page.return_value = PageStatus.CRASHED
        monitor = make_monitor(parts)
        with patch.object(alarmmonitor, "ChromiumBrowserController") as browser_class:
            monitor._check_browser_status()
        old_browser.terminate.assert_called_once()
        browser_class.return_value.start.assert_called_once()
        assert monitor.browser_controller is browser_class.return_value
        assert "crashed" in parts["mail_sender"].send_message.call_args.args[0]

    @pytest.mark.parametrize("status", [PageStatus.OK, PageStatus.PENDING])
    def test_keeps_browser_if_page_did_not_crash(self, parts, status):
        parts["browser_controller"].check_page.return_value = status
        monitor = make_monitor(parts)
        monitor._check_browser_status()
        assert monitor.browser_controller is parts["browser_controller"]
        parts["browser_controller"].terminate.assert_not_called()
        parts["mail_sender"].send_message.assert_not_called()

    def test_no_mail_if_errors_are_not_sent(self, parts):
        parts["browser_controller"].is_alive.return_value = False
        monitor = make_monitor(parts, send_errors=False)
        with patch.object(alarmmonitor, "ChromiumBrowserController"):
            monitor._check_browser_status()
        parts["mail_sender"].send_message.assert_not_called()


class TestRun:
    def test_stops_on_keyboard_interrupt_and_cleans_up(self, parts):
        parts["hdmi_cec_controller"].is_on.return_value = True
        monitor = make_monitor(parts, send_starts=True)

        with (
            patch.object(monitor, "_run_helper"),
            patch.object(monitor.scheduler, "run", side_effect=KeyboardInterrupt),
        ):
            monitor.run()

        parts["mail_sender"].send_message.assert_called_once_with("The AlarmMonitor has started.")
        parts["hdmi_cec_controller"].standby.assert_called_once()
        parts["browser_controller"].terminate.assert_called_once()

    def test_no_standby_if_tv_is_off(self, parts):
        parts["hdmi_cec_controller"].is_on.return_value = False
        monitor = make_monitor(parts)
        with (
            patch.object(monitor, "_run_helper"),
            patch.object(monitor.scheduler, "run", side_effect=KeyboardInterrupt),
        ):
            monitor.run()
        parts["hdmi_cec_controller"].standby.assert_not_called()
        parts["mail_sender"].send_message.assert_not_called()

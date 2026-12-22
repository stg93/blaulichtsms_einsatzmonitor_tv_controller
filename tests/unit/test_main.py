import configparser
import logging
from unittest.mock import patch

import pytest

import main
from chromiumbrowsercontroller import DEFAULT_DASHBOARD_URL
from hdmiceccontroller import CecLogging


@pytest.fixture(autouse=True)
def logger(monkeypatch):
    monkeypatch.setattr(main, "logger", logging.getLogger("test_main"))


def make_config(**alarmmonitor) -> configparser.ConfigParser:
    config = configparser.ConfigParser()
    config["Alarmmonitor"] = alarmmonitor
    return config


class TestGetCecController:
    def test_disabled(self):
        with patch.object(main, "NoCecController") as controller_class:
            controller = main.get_cec_controller(make_config(cec_mode="0"), False, None)
        assert controller is controller_class.return_value
        controller_class.assert_called_once_with(False, None)

    def test_python_cec(self):
        with patch.object(main, "PythonCecController") as controller_class:
            main.get_cec_controller(make_config(cec_mode="2"), True, "sender")
        controller_class.assert_called_once_with(True, "sender")

    def test_lib_cec_with_settings(self):
        config = make_config(cec_mode="1", cec_logging="31", cec_device_id="4")
        with patch.object(main, "LibCecController") as controller_class:
            main.get_cec_controller(config, False, None)
        controller_class.assert_called_once_with(
            False, None, debug_level=CecLogging.CEC_LOG_ALL, device_id="4"
        )

    def test_lib_cec_defaults(self):
        with patch.object(main, "LibCecController") as controller_class:
            main.get_cec_controller(make_config(cec_mode="1"), False, None)
        controller_class.assert_called_once_with(
            False, None, debug_level=CecLogging.CEC_LOG_ERROR, device_id="1"
        )

    @pytest.mark.parametrize("cec_mode", ["7", "abc"])
    def test_invalid_mode_falls_back_to_lib_cec(self, cec_mode):
        with patch.object(main, "LibCecController") as controller_class:
            main.get_cec_controller(make_config(cec_mode=cec_mode), False, None)
        controller_class.assert_called_once()

    def test_invalid_logging_falls_back_to_errors(self):
        config = make_config(cec_mode="1", cec_logging="3")
        with patch.object(main, "LibCecController") as controller_class:
            main.get_cec_controller(config, False, None)
        assert controller_class.call_args.kwargs["debug_level"] == CecLogging.CEC_LOG_ERROR


def test_get_logging_config_reads_yaml(tmp_path):
    path = tmp_path / "logging.yaml"
    path.write_text("version: 1\nhandlers:\n  console:\n    class: logging.StreamHandler\n")
    assert main.get_logging_config(str(path)) == {
        "version": 1,
        "handlers": {"console": {"class": "logging.StreamHandler"}},
    }


def test_set_up_logging_creates_logger():
    with patch("logging.config.dictConfig") as dict_config:
        main.set_up_logging({"version": 1})
    dict_config.assert_called_once_with({"version": 1})
    assert main.logger.name == "main"


def test_invalid_device_id_falls_back_to_default():
    config = make_config(cec_mode="1")
    with (
        patch.object(config, "get", side_effect=ValueError),
        patch.object(main, "LibCecController") as controller_class,
    ):
        main.get_cec_controller(config, False, None)
    assert controller_class.call_args.kwargs["device_id"] == "1"


class TestMain:
    CONFIG_INI = """\
[blaulichtSMS Einsatzmonitor]
customer_id = 123456
username = monitor
password = secret
show_infos = True
{extra}
[Alarmmonitor]
hdmi_cec_device_on_time = 600
polling_interval = 30
send_errors = True
send_starts = False
cec_mode = 0
"""

    @pytest.mark.parametrize(
        ("extra", "expected_url"),
        [
            ("", DEFAULT_DASHBOARD_URL),
            ("dashboard_url =", DEFAULT_DASHBOARD_URL),
            ("dashboard_url = https://example.test", "https://example.test"),
        ],
    )
    def test_wires_up_and_runs_the_monitor(self, tmp_path, monkeypatch, extra, expected_url):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.ini").write_text(self.CONFIG_INI.format(extra=extra))
        with (
            patch.object(main, "get_logging_config"),
            patch.object(main, "set_up_logging"),
            patch.object(main, "AlarmMonitorMailSender") as mail_sender,
            patch.object(main, "BlaulichtSmsController") as blaulichtsms,
            patch.object(main, "ChromiumBrowserController") as browser,
            patch.object(main, "AlarmMonitor") as monitor,
        ):
            blaulichtsms.return_value.get_session.return_value = "session"
            main.main()

        blaulichtsms.assert_called_once_with(
            "123456", "monitor", "secret", alarm_duration=600, show_infos=True
        )
        browser.assert_called_once_with("session", expected_url)
        args = monitor.call_args.args
        assert args[:4] == (30, True, False, blaulichtsms.return_value)
        assert isinstance(args[4], main.NoCecController)
        assert args[5:] == (browser.return_value, mail_sender.return_value)
        monitor.return_value.run.assert_called_once()

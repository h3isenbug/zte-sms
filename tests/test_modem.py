"""Offline tests. Intercept HTTP after requests builds the actual wire data."""

import json
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from http.client import HTTPMessage
from io import BytesIO
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl, urlsplit

import requests
from urllib3 import HTTPResponse

from zte_sms import Modem, ModemError, SmsTag

RD = "d5cfead94f5350c12c322b5b664544c1"
AD = "636d7ea5b7c7e12b019280d7beb7d803"


def reply(data, *, login=False, status=200):
    headers = HTTPMessage()
    if login:
        headers["Set-Cookie"] = "stok=test-token; Path=/"
    return HTTPResponse(
        status=status,
        body=BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode()),
        headers=dict(headers),
        original_response=Mock(msg=headers),
        preload_content=False,
    )


class ModemTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.http = stack.enter_context(
            patch("urllib3.connectionpool.HTTPConnectionPool.urlopen")
        )
        self.http.side_effect = []
        self.modem = stack.enter_context(Modem())

    def fields(self, index):
        request = self.http.call_args_list[index].kwargs
        url = urlsplit(request["url"])
        if request["method"] == "GET":
            self.assertEqual(url.path, "/goform/goform_get_cmd_process")
            params = dict(parse_qsl(url.query))
            self.assertTrue(params.pop("_").isdigit())
            return params
        self.assertEqual(request["method"], "POST")
        self.assertEqual(url.path, "/goform/goform_set_cmd_process")
        self.assertEqual(request["headers"]["Origin"], "http://192.168.2.1")
        return dict(parse_qsl(request["body"]))

    def test_login_and_read(self):
        self.http.side_effect = [
            reply({"result": "0"}, login=True),
            reply({"messages": [{"id": "35", "content": "062A0633062A"}]}),
        ]
        self.modem.login("hello")
        self.assertEqual(
            self.fields(0),
            {
                "isTest": "false",
                "goformId": "LOGIN",
                "password": "aGVsbG8=",
            },
        )
        self.assertEqual(self.modem.get_chat_list(), [{"id": "35", "content": "تست"}])
        self.assertEqual(
            self.http.call_args_list[1].kwargs["headers"]["Cookie"], "stok=test-token"
        )
        self.assertEqual(
            self.fields(1),
            {
                "isTest": "false",
                "cmd": "sms_data_total",
                "page": "0",
                "data_per_page": "500",
                "mem_store": "1",
                "tags": "10",
                "order_by": "order by id desc",
            },
        )

    def test_read_dates(self):
        messages = [
            {"date": "26,12,04,12,09,31,+14"},
            {"date": "26,12,04,12,09,31,-16"},
            {"date": "26;12;18;13;51;31;+3.5"},
            {"date": "24,02,29,01,02,03"},
            {"date": "26,02,30,01,02,03"},
            {"date": None},
            {"date": "unknown"},
        ]
        self.http.side_effect = [reply({"messages": messages}) for _ in range(2)]
        decoded = self.modem.get_chat_list()
        self.assertEqual(decoded[0]["date"], "2026-12-04 12:09:31+03:30")
        self.assertEqual(decoded[0]["date_raw"], messages[0]["date"])
        self.assertEqual(decoded[1]["date"], "2026-12-04 12:09:31-04:00")
        self.assertEqual(decoded[2]["date"], "2026-12-18 13:51:31+03:30")
        self.assertEqual(decoded[3]["date"], "2024-02-29 01:02:03")
        self.assertEqual(decoded[4:], messages[4:])
        self.assertEqual(self.modem.get_chat_list(decode=False), messages)

    def test_login_failure(self):
        self.http.side_effect = [reply({"result": "3"})]
        with self.assertRaisesRegex(ModemError, "bad password"):
            self.modem.login("invalid")

    def test_password_constructor_manages_session(self):
        self.http.side_effect = [
            reply({"result": "0"}, login=True),
            reply({"messages": []}),
            reply({"RD": RD}),
            reply({"result": "success"}),
        ]
        modem = Modem(password="hello")
        self.assertEqual(self.fields(0)["goformId"], "LOGIN")
        self.assertEqual(self.fields(0)["password"], "aGVsbG8=")
        with modem:
            self.assertEqual(modem.get_chat_list(), [])
            self.assertEqual(
                self.http.call_args_list[1].kwargs["headers"]["Cookie"],
                "stok=test-token",
            )
        self.assertEqual(self.fields(3)["goformId"], "LOGOUT")
        self.assertEqual(self.fields(3)["AD"], AD)
        modem.close()
        self.assertEqual(self.http.call_count, 4)

    def test_constructor_rejected_password_closes_http_session(self):
        self.http.side_effect = [reply({"result": "3"})]
        with patch("requests.Session.close") as close:
            with self.assertRaisesRegex(ModemError, "bad password"):
                Modem(password="invalid")
            close.assert_called_once()
        self.assertEqual(self.http.call_count, 1)

    def test_refresh_version_updates_command_and_logout_signatures(self):
        self.http.side_effect = [
            reply({"result": "0"}, login=True),
            reply({"wa_inner_version": "inner", "cr_version": "cr"}),
            reply({"RD": "first"}),
            reply({"result": "success"}),
            reply({"RD": RD}),
            reply({"result": "success"}),
        ]
        with Modem(password="hello") as modem:
            self.assertEqual(modem.refresh_version(), ("inner", "cr"))
            modem.set_sms_as_read(8)
            self.assertEqual(self.fields(3)["AD"], modem.calculate_ad("first"))
        self.assertEqual(self.fields(1)["cmd"], "Language,cr_version,wa_inner_version")
        self.assertEqual(self.fields(1)["multi_data"], "1")
        self.assertEqual(self.fields(4)["cmd"], "RD")
        self.assertEqual(
            self.fields(5),
            {
                "isTest": "false",
                "goformId": "LOGOUT",
                "AD": "a6254b5793e41bcc9d2f87e2cabc4ead",
            },
        )
        self.assertEqual(
            self.http.call_args_list[5].kwargs["headers"]["Cookie"], "stok=test-token"
        )
        self.assertFalse(modem._session.cookies)

    def test_logout_error_preserves_operation_error(self):
        self.http.side_effect = [
            reply({"result": "4"}, login=True),
            reply({"RD": RD}),
            reply({"result": "fail"}),
        ]
        with (
            self.assertRaisesRegex(RuntimeError, "original"),
            Modem(password="hello", rd0="manual"),
        ):
            raise RuntimeError("original")
        self.assertEqual(self.fields(2)["goformId"], "LOGOUT")

    def test_message_status_and_direction(self):
        statuses = ["read", "unread", "sent", "failed", "draft", "unknown"]
        rows = [
            {"id": i, "tag": t, "content": "0041000900420000"}
            for i, t in enumerate(["0", 1, "2", 3, "4", "99"])
        ]
        self.http.side_effect = [reply({"messages": rows}) for _ in range(2)]
        messages = self.modem.get_all_sms()
        self.assertEqual([m["status"] for m in messages], statuses)
        self.assertEqual(
            [m["direction"] for m in messages],
            ["incoming"] * 2 + ["outgoing"] * 3 + ["unknown"],
        )
        self.assertEqual(messages[0]["content"], "A\tB")
        self.assertEqual(self.modem.get_all_sms(SmsTag.SENT, decode=False), [rows[2]])

    def test_pagination_deduplicates_before_marking_unread(self):
        first = [{"id": i, "tag": "0"} for i in range(501, 1, -1)]
        first[-1]["tag"] = "1"
        self.http.side_effect = [
            reply({"messages": first}),
            reply(
                {"messages": [first[-1], {"id": "1", "tag": 1}, {"id": "0", "tag": 2}]}
            ),
            reply({"RD": RD}),
            reply({"result": "success"}),
            reply({"sms_cmd_status_result": "3"}),
        ]
        self.assertEqual(self.modem.set_all_sms_as_read(wait=True), 2)
        self.assertEqual(self.fields(1)["page"], "1")
        self.assertEqual(
            self.fields(3),
            {
                "isTest": "false",
                "goformId": "SET_MSG_READ",
                "tag": "0",
                "msg_id": "2;1;",
                "AD": AD,
            },
        )
        self.assertEqual(self.fields(4)["sms_cmd"], "5")

    def test_repeated_full_page_does_not_trigger_bulk_delete(self):
        page = {"messages": [{"id": i} for i in range(500)]}
        self.http.side_effect = [reply(page), reply(page)]
        with self.assertRaisesRegex(ModemError, "repeated"):
            self.modem.delete_all_sms()
        self.assertEqual(self.http.call_count, 2)

    def test_tag_zero_only_deletes_read_messages(self):
        self.http.side_effect = [
            reply({"messages": [{"id": 9, "tag": "0"}, {"id": 7, "tag": 1}]}),
            reply({"RD": RD}),
            reply({"result": "success"}),
            reply({"sms_cmd_status_result": "3"}),
        ]
        self.assertEqual(self.modem.delete_all_sms(tag=0), 1)
        self.assertEqual(self.fields(2)["msg_id"], "9;")
        self.assertEqual(self.fields(2)["goformId"], "DELETE_SMS")

    def test_invalid_or_empty_selection_never_writes(self):
        for tag in ("", "all", 10, False):
            with self.assertRaises(ValueError):
                self.modem.delete_all_sms(tag)
        self.http.assert_not_called()
        self.http.side_effect = [reply({"messages": []}) for _ in range(2)]
        self.assertEqual(self.modem.set_all_sms_as_read(), 0)
        self.assertEqual(self.modem.delete_all_sms(), 0)
        self.assertEqual(self.http.call_count, 2)

    def test_capacity_info(self):
        self.http.side_effect = [
            reply(
                {"sms_nv_total": "100", "sms_nvused_total": "12", "sms_sim_total": 0}
            ),
            reply({"sms_nv_total": "?"}),
        ]
        self.assertEqual(
            self.modem.get_sms_capacity_info(),
            {"sms_nv_total": 100, "sms_nvused_total": 12, "sms_sim_total": 0},
        )
        self.assertEqual(self.fields(0)["cmd"], "sms_capacity_info")
        with self.assertRaises(ModemError):
            self.modem.get_sms_capacity_info()

    def test_send(self):
        self.http.side_effect = [
            reply({"RD": RD}),
            reply({"result": "success"}),
            reply({"sms_cmd_status_result": "1"}),
            reply({"sms_cmd_status_result": "3"}),
        ]
        tz = timezone(timedelta(hours=3.5))
        with (
            patch("zte_sms._sms.datetime") as clock,
            patch("zte_sms.modem.time.sleep") as sleep,
        ):
            clock.now.return_value.astimezone.return_value = datetime(
                2026, 12, 18, 13, 51, 31, tzinfo=tz
            )
            self.modem.send_sms("+12345", "تست")
            self.assertEqual(sleep.call_count, 2)
        self.assertEqual(self.fields(0), {"isTest": "false", "cmd": "RD"})
        self.assertEqual(
            self.fields(1),
            {
                "isTest": "false",
                "goformId": "SEND_SMS",
                "notCallback": "true",
                "Number": "+12345",
                "sms_time": "26;12;18;13;51;31;+3.5",
                "MessageBody": "062A0633062A",
                "ID": "-1",
                "encode_type": "UNICODE",
                "AD": AD,
            },
        )
        self.assertEqual(
            self.fields(2),
            {"isTest": "false", "cmd": "sms_cmd_status_info", "sms_cmd": "4"},
        )
        self.assertEqual(self.fields(2), self.fields(3))

    def test_delete_uses_fresh_rd(self):
        self.http.side_effect = [
            reply({"RD": RD}),
            reply({"result": "success"}),
            reply({"sms_cmd_status_result": "3"}),
            reply({"RD": "other"}),
            reply({"result": "success"}),
        ]
        self.modem.delete_sms("35")
        self.modem.delete_sms([42, 43], wait=False)
        self.assertEqual(
            self.fields(1),
            {
                "isTest": "false",
                "goformId": "DELETE_SMS",
                "notCallback": "true",
                "msg_id": "35;",
                "AD": AD,
            },
        )
        self.assertEqual(self.fields(2)["sms_cmd"], "6")
        self.assertEqual(self.fields(3)["cmd"], "RD")
        self.assertEqual(self.fields(4)["msg_id"], "42;43;")
        self.assertEqual(self.fields(4)["AD"], self.modem.calculate_ad("other"))
        self.assertNotEqual(self.fields(4)["AD"], AD)

    def test_invalid_ids(self):
        for ids in ([], "", "35;42", -1, [1, "invalid"]):
            with self.assertRaises(ValueError):
                self.modem.delete_sms(ids)
        self.http.assert_not_called()

    def test_missing_rd_stops_before_post(self):
        self.http.side_effect = [reply({})]
        with self.assertRaisesRegex(ModemError, "Missing RD"):
            self.modem.delete_sms(35)
        self.assertEqual(self.http.call_count, 1)

    def test_status_failure(self):
        self.http.side_effect = [
            reply({"RD": RD}),
            reply({"result": "success"}),
            reply({"sms_cmd_status_result": "2"}),
        ]
        with self.assertRaisesRegex(ModemError, "DELETE_SMS failed"):
            self.modem.delete_sms(35)

    def test_timeout_does_not_resend(self):
        self.http.side_effect = [reply({"RD": RD}), reply({"result": "success"})]
        self.modem.status_timeout = 0
        with self.assertRaises(TimeoutError):
            self.modem.send_sms("012345", "hello")
        self.assertEqual(self.http.call_count, 2)

    def test_expired_poll_budget_does_not_start_another_request(self):
        self.http.side_effect = [
            reply({"RD": RD}),
            reply({"result": "success"}),
            reply({"sms_cmd_status_result": "1"}),
        ]
        self.modem.status_timeout = 0.5
        with (
            patch("zte_sms.modem.time") as clock,
            self.assertRaises(TimeoutError),
        ):
            clock.monotonic.side_effect = [0, 0, 0.25, 0.5]
            self.modem.delete_sms(123)
        clock.sleep.assert_called_once_with(0.25)
        self.assertEqual(self.http.call_count, 3)
        self.assertEqual(self.http.call_args.kwargs["timeout"].read_timeout, 0.5)

    def test_missing_status_does_not_retry_command(self):
        self.http.side_effect = [
            reply({"RD": RD}),
            reply({"result": "success"}),
            reply({}),
        ]
        with self.assertRaisesRegex(ModemError, "Completion is unknown"):
            self.modem.delete_sms(35)
        self.assertEqual(self.http.call_count, 3)

    def test_rejected_send_does_not_poll(self):
        self.http.side_effect = [reply({"RD": RD}), reply({"result": "fail"})]
        with self.assertRaisesRegex(ModemError, "SEND_SMS rejected"):
            self.modem.send_sms("0123", "hello")
        self.assertEqual(self.http.call_count, 2)

    def test_response_errors(self):
        self.http.side_effect = [
            reply(b"<html>Login</html>"),
            reply([]),
            reply({"messages": [None]}),
            reply({"messages": []}, status=302),
            reply({}, status=503),
        ]
        for expected in ("Expected JSON", "JSON object", "Invalid SMS record", "302"):
            with (
                self.subTest(expected=expected),
                self.assertRaisesRegex(ModemError, expected),
            ):
                self.modem.get_chat_list()
        with self.assertRaises(requests.HTTPError):
            self.modem.get_chat_list()

    def test_configuration_validation_precedes_login(self):
        for settings in (
            {"base_url": "missing-scheme"},
            {"base_url": "http://user:pass@host"},
            {"base_url": "https://host?some=query"},
            {"timeout": 0},
            {"status_timeout": -1},
            {"status_timeout": float("inf")},
            {"timeout": float("nan")},
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                Modem(password="hello", **settings)
        self.http.assert_not_called()

    def test_invalid_page_does_not_make_request(self):
        for page, size in [(-1, 1), (0, 0), (False, 50), (1, 1.5)]:
            with self.subTest(page=page, size=size), self.assertRaises(ValueError):
                self.modem.get_chat_list(page, size)
        self.http.assert_not_called()

    def test_close_is_final_even_when_logout_fails(self):
        self.http.side_effect = [
            reply({"result": "0"}, login=True),
            reply({"RD": RD}),
            reply({"result": "fail"}),
        ]
        modem = Modem(password="hello")
        with self.assertRaisesRegex(ModemError, "Logout failed"):
            modem.close()
        modem.close()
        with self.assertRaisesRegex(ModemError, "closed"):
            modem.get_chat_list()
        self.assertEqual(self.http.call_count, 3)

    def test_non_numeric_id_prevents_entire_bulk_delete(self):
        self.http.side_effect = [reply({"messages": [{"id": "1"}, {"id": "2;3"}]})]
        with self.assertRaisesRegex(ModemError, "invalid SMS ID"):
            self.modem.delete_all_sms()
        self.assertEqual(self.http.call_count, 1)

    def test_unicode_and_malformed_content(self):
        records = [
            {"content": value}
            for value in ("D83DDE00", "D800", "A B C D ", "plain text")
        ]
        self.http.side_effect = [reply({"messages": records})]
        self.assertEqual(self.modem.get_chat_list(), [{"content": "😀"}, *records[1:]])

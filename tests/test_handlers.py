"""The two HTTP entry points, with Gmail, Firestore and Telegram mocked."""
import base64
import json
from unittest import mock

import main


class Request:
    def __init__(self, body=None, headers=None):
        self._body, self.headers = body, headers or {}

    def get_json(self, silent=False):
        return self._body


def push(history_id):
    data = base64.b64encode(json.dumps({"emailAddress": "a@b.com", "historyId": history_id}).encode()).decode()
    return Request({"message": {"data": data}})


def test_push_handler_rejects_a_bad_body():
    assert main.gmail_push_handler(Request(None)) == ("Bad request", 400)


def test_first_notification_only_stores_the_history_id():
    with mock.patch.object(main, "get_gmail_service"), \
         mock.patch.object(main.state, "get_history_id", return_value=None), \
         mock.patch.object(main.state, "advance_history_id") as advance, \
         mock.patch.object(main, "process_spam", return_value=0), \
         mock.patch.object(main, "prepare_alert") as prepare:
        body, status = main.gmail_push_handler(push("555"))
    assert status == 200 and "Processed 0 messages" in body
    advance.assert_called_with("555")
    prepare.assert_not_called()


def test_failed_message_returns_500_so_pubsub_retries():
    with mock.patch.object(main, "get_gmail_service"), \
         mock.patch.object(main, "resolve_message_ids", return_value=["m1"]), \
         mock.patch.object(main.state, "claim_message", return_value=True), \
         mock.patch.object(main.state, "finish_message") as finish, \
         mock.patch.object(main.state, "advance_history_id") as advance, \
         mock.patch.object(main, "process_spam", return_value=0), \
         mock.patch.object(main, "prepare_alert", side_effect=RuntimeError("boom")):
        assert main.gmail_push_handler(push("600")) == ("Retry", 500)
    assert finish.call_args[0][1] == "error"
    advance.assert_not_called()  # the history id only moves forward when everything succeeded


def test_alert_is_sent_and_recorded():
    with mock.patch.object(main, "get_gmail_service"), \
         mock.patch.object(main, "resolve_message_ids", return_value=["m1"]), \
         mock.patch.object(main.state, "claim_message", return_value=True), \
         mock.patch.object(main.state, "save_alert"), \
         mock.patch.object(main.state, "finish_message") as finish, \
         mock.patch.object(main.state, "advance_history_id"), \
         mock.patch.object(main.delivery, "deliver") as deliver, \
         mock.patch.object(main.voice, "send_voice_notes"), \
         mock.patch.object(main, "process_spam", return_value=0), \
         mock.patch.object(main, "prepare_alert", return_value=("alert", {"important": True}, "📢 hi")):
        body, status = main.gmail_push_handler(push("700"))
    assert status == 200 and "sent 1 alerts" in body
    deliver.assert_called_once_with("m1", "📢 hi")
    assert finish.call_args[0][1] == "sent"


def test_maintenance_actions_are_routed():
    with mock.patch.object(main, "renew_watch", return_value=("{}", 200)) as renew:
        main.gmail_push_handler(Request({"action": "renew_watch"}))
    renew.assert_called_once()
    with mock.patch.object(main, "get_gmail_service"), mock.patch.object(main.unseen, "remind", return_value=2):
        assert main.gmail_push_handler(Request({"action": "remind_unseen"})) == ("2", 200)


def test_telegram_webhook_needs_the_secret():
    assert main.telegram_webhook(Request({"message": {}}, {"X-Telegram-Bot-Api-Secret-Token": "wrong"})) == ("Forbidden", 403)


def test_telegram_webhook_ignores_unregistered_chats():
    update = {"message": {"chat": {"id": 42}, "text": "/unseen"}}
    with mock.patch.object(main.language, "is_registered", return_value=False), \
         mock.patch.object(main.telegram_io, "send") as send:
        assert main.telegram_webhook(Request(update, {"X-Telegram-Bot-Api-Secret-Token": "s3cret"})) == ("OK", 200)
    send.assert_not_called()

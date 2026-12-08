"""Make every module importable without Google Cloud credentials or network.

- Environment variables the modules read at import time get harmless test values.
- google.cloud.firestore.Client is replaced by a MagicMock before state.py creates its client.
Nothing in the tests talks to Gmail, Firestore, Gemini or Telegram.
"""
import os
import sys
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TEST_ENV = {
    "GEMINI_API_KEY": "test-key",
    "USER_NAME": "Asha Kumari",
    "USER_REG_NO": "22BCE7001",
    "USER_NEO_ID": "VTP1234",
    "USER_PROGRAM": "B.Tech",
    "USER_BRANCH": "CSE",
    "TELEGRAM_BOT_TOKEN": "123:test",
    "TELEGRAM_CHAT_ID": "1111",
    "TELEGRAM_WEBHOOK_SECRET": "s3cret",
    "GMAIL_TOKEN_JSON": "{}",
    "PUBSUB_TOPIC": "projects/test/topics/gmail-notifications",
}
for key, value in TEST_ENV.items():
    os.environ.setdefault(key, value)

import google.cloud.firestore as _firestore  # noqa: E402

_firestore.Client = mock.MagicMock(name="firestore.Client")

"""Simulate the Gmail IMAP extensions and SMTP app-password transport without sockets."""
from unittest.mock import patch
import unittest

from scripts import mail

CONFIG = {"MAIL_USER": "agent@example.test", "MAIL_APP_PASSWORD": "fake"}
FOLDERS = [b'(\\All) "/" "[Google Mail]/All Mail"', b'(\\Junk) "/" "[Google Mail]/Spam"',
           b'(\\Trash) "/" "[Google Mail]/Bin"']


class Transports(unittest.TestCase):
    @patch.object(mail.imaplib, "IMAP4_SSL")
    def test_sweep_finds_spam_with_peek_and_standard_gmail_ids(self, connection):
        m = connection.return_value
        m.capability.return_value = ("OK", [b"X-GM-EXT-1 UIDPLUS"])
        m.list.return_value = ("OK", FOLDERS)
        m.select.return_value = ("OK", [b"1"])
        def uid(cmd, *args):
            if cmd == "SEARCH":
                return "OK", [b"23" if "Spam" in m.select.call_args.args[0] else b""]
            self.assertEqual(cmd, "FETCH")
            self.assertIn("BODY.PEEK", args[1])
            return "OK", [(b"1 (UID 23 FLAGS () X-GM-MSGID 255 X-GM-THRID 31 X-GM-LABELS ()",
                           b"From: jobs@example.test\r\nSubject: Offer of employment\r\n\r\nWe are pleased to offer you the role."), b")"]
        m.uid.side_effect = uid
        with mail.imap(CONFIG) as box:
            result = mail.sweep(box, 1, 50, False)
            self.assertEqual(result["count"], 1)
            self.assertRegex(result["messages"][0], r"^ff .*offer\?.*\[spam\]")
            self.assertEqual(box.show("ff")["thread"], "1f")
            self.assertTrue(box.show("ff")["unread"])
        m.logout.assert_called_once()

    @patch.object(mail.smtplib, "SMTP")
    def test_no_starttls_means_no_password(self, connection):
        smtp = connection.return_value
        smtp.has_extn.return_value = False
        with self.assertRaises(mail.MailError):
            mail.smtp_send(dict(CONFIG, MAIL_SMTP_SSL="0"), None)
        smtp.login.assert_not_called()
        smtp.quit.assert_called_once()

    @patch.object(mail.smtplib, "SMTP_SSL")
    def test_timeout_after_send_never_retries(self, connection):
        smtp = connection.return_value
        smtp.send_message.side_effect = TimeoutError()
        msg = mail.build(CONFIG, "jobs@example.test", "Application", "Sample")
        with self.assertRaises(TimeoutError):
            mail.smtp_send(CONFIG, msg)
        smtp.send_message.assert_called_once_with(msg)
        smtp.quit.assert_called_once()

import json
import unittest
from unittest.mock import patch

from backend.app.web import website_enquiries as enquiries


class Request:
    def __init__(self, payload, origin="https://www.example.test"):
        self.body = json.dumps(payload).encode()
        self.headers = {
            "Origin": origin,
            "Content-Type": "application/json",
            "Content-Length": str(len(self.body)),
        }
        self.client_address = ("192.0.2.1", 12345)
        self.response = None

    def read_body(self, size):
        assert size == len(self.body)
        return self.body

    def send_json(self, payload, status=200, headers=None):
        self.response = (status, payload)


class WebsiteEnquiriesTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict("os.environ", {
            "WEBSITE_ENQUIRY_ORIGINS": "https://www.example.test",
            "WEBSITE_ENQUIRY_SMTP_HOST": "mailpit",
            "WEBSITE_ENQUIRY_SMTP_PORT": "1025",
            "WEBSITE_ENQUIRY_SMTP_TLS": "false",
            "WEBSITE_ENQUIRY_SMTP_USERNAME": "",
            "WEBSITE_ENQUIRY_SMTP_PASSWORD": "",
            "WEBSITE_ENQUIRY_FROM": "Website <enquiries@example.test>",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        for attempts in enquiries.recent_attempts.values():
            attempts.clear()
            self.addCleanup(attempts.clear)
        self.payload = {"name": "Sample Customer", "email": "sample@example.test", "topic": "Lender"}

    def request(self, payload, site="valux", origin="https://www.example.test"):
        request = Request(payload, origin)
        self.assertTrue(enquiries.handle_post(request, enquiries.PREFIX + site))
        return request.response

    @patch.object(enquiries.smtplib, "SMTP")
    def test_routes_plain_text_to_fixed_business_inboxes(self, smtp):
        valux_fields = {**self.payload, "organisation": "Sample Lending"}
        self.assertEqual(self.request(valux_fields), (200, {"ok": True}))
        sln_fields = {**self.payload, "topic": "Progress inspection", "locality": "Sample area", "message": "<b>Example</b>"}
        self.assertEqual(self.request(sln_fields, site="sln"), (200, {"ok": True}))
        calls = smtp.return_value.__enter__.return_value.send_message.call_args_list
        messages = [call.args[0] for call in calls]
        self.assertEqual([str(message["To"]) for message in messages], ["support@valuxtech.com", "support.sln@valuxtech.com"])
        self.assertIn("Organisation: Sample Lending", messages[0].get_content())
        self.assertEqual(messages[1].get_content_type(), "text/plain")
        self.assertIn("Property locality: Sample area", messages[1].get_content())
        self.assertNotIn("Reply-To", messages[1])

    @patch.object(enquiries, "send_enquiry")
    def test_rejects_malformed_fields_and_cross_site_requests(self, send):
        self.assertEqual(self.request(self.payload, origin="https://elsewhere.example.test")[0], 403)
        for changes in [
            {"email": "<sample@example.test>"},
            {"email": "sample@example.test,other@example.test"},
            {"email": "sample@example.test\r\nCc: other@example.test"},
            {"name": "  "},
            {"topic": "unknown"},
            {"message": "a" * 501},
            {"organisation": "a" * 121},
            {"organisation": "Sample Lending\r\nCc: other@example.test"},
            {"recipient": "other@example.test"},
        ]:
            with self.subTest(changes=changes):
                self.assertEqual(self.request({**self.payload, **changes})[0], 400)
        request = Request(self.payload)
        request.headers["Content-Length"] = str(enquiries.MAX_REQUEST_BYTES + 1)
        enquiries.handle_post(request, enquiries.PREFIX + "valux")
        self.assertEqual(request.response[0], 413)
        send.assert_not_called()

    @patch.object(enquiries, "send_enquiry")
    def test_limits_attempts_and_reports_delivery_failure(self, send):
        send.side_effect = OSError("relay unavailable")
        self.assertEqual(self.request(self.payload)[0], 503)
        send.side_effect = None
        for _ in range(enquiries.MAX_PEER_ATTEMPTS - 1):
            self.assertEqual(self.request(self.payload)[0], 200)
        self.assertEqual(self.request(self.payload)[0], 429)
        self.assertEqual(send.call_count, enquiries.MAX_PEER_ATTEMPTS)


if __name__ == "__main__":
    unittest.main()

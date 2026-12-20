import unittest
from email.message import EmailMessage

from gmail.swelist import parse_digest


def digest(count=2, scheme="https"):
    mail = EmailMessage()
    mail["From"] = "SWE List <noreply@swelist.com>"
    mail["Subject"] = f"✨ {count} New Internships Posted Today"
    mail.set_content("See HTML version")
    mail.add_alternative(f"""
        <p><a href="https://example.com/ad">Sponsor</a></p>
        <p class="internship"><strong>A &amp; B:</strong> <a href="{scheme}://example.com/1">QA Intern</a></p>
        <p class="internship"><strong>A &amp; B:</strong> <a href="https://example.com/2">QA Intern</a></p>
        <p><a href="https://example.com/stop">Unsubscribe</a></p>""", subtype="html")
    return mail.as_bytes()


class DigestTest(unittest.TestCase):
    def test_distinct_jobs_same_title(self):
        self.assertEqual(parse_digest(digest()), [
            {"company": "A & B", "title": "QA Intern", "job_url": f"https://example.com/{i}"}
            for i in (1, 2)
        ])

    def test_count_mismatch(self):
        with self.assertRaisesRegex(ValueError, "parsed 2"):
            parse_digest(digest(count=3))

    def test_bad_url(self):
        with self.assertRaisesRegex(ValueError, "Invalid internship"):
            parse_digest(digest(scheme="file"))

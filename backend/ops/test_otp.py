import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import extract_otp


class OtpExtractorTests(unittest.TestCase):
    def test_keyword_otp(self):
        self.assertEqual(extract_otp("Your OTP is 482913"), ("482913", 1.0))

    def test_verification_code(self):
        code, confidence = extract_otp("Your verification code: 7315")
        self.assertEqual(code, "7315")
        self.assertEqual(confidence, 0.95)

    def test_number_first(self):
        code, confidence = extract_otp("839201 is your OTP")
        self.assertEqual(code, "839201")
        self.assertEqual(confidence, 0.95)

    def test_no_false_positive_without_keyword(self):
        self.assertEqual(extract_otp("Your order number is 482913"), (None, 0.0))


if __name__ == "__main__":
    unittest.main()

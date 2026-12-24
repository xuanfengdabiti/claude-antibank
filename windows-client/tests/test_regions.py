import unittest

from client.regions import US_TIMEZONES, get_region


class RegionTests(unittest.TestCase):
    def test_gb_is_automatic(self):
        profile = get_region("GB")
        self.assertEqual(profile.locale, "en-GB")
        self.assertEqual(profile.windows_timezone, "GMT Standard Time")

    def test_us_requires_confirmed_timezone(self):
        with self.assertRaises(ValueError):
            get_region("US")
        for timezone_name in US_TIMEZONES:
            profile = get_region("US", timezone_name)
            self.assertEqual(profile.locale, "en-US")
            self.assertEqual(profile.windows_timezone, timezone_name)

    def test_other_regions_are_closed(self):
        with self.assertRaises(ValueError):
            get_region("JP")


if __name__ == "__main__":
    unittest.main()

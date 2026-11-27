import _env  # noqa: F401
import time
import unittest

from radar.common import config
from radar.filters import is_closed, is_person, norm, offer_key, posted_at, prefilter

F = config()["filter"]


class PreFilter(unittest.TestCase):
    def test_offer_passes(self):
        self.assertTrue(prefilter("Notre équipe M&A recrute un(e) stagiaire Analyste pour janvier 2027", F))
        self.assertTrue(prefilter("We are looking for an off-cycle intern in Private Equity", F))

    def test_needs_role_and_field(self):
        self.assertFalse(prefilter("Notre équipe marketing recrute un stagiaire", F))     # role, no field
        self.assertFalse(prefilter("Great quarter for our private equity fund", F))      # field, no role

    def test_whole_words_for_roles(self):
        self.assertFalse(prefilter("International private equity conference in Paris", F))
        self.assertFalse(prefilter("An early stage fund in private equity", F))          # "stage" in English
        self.assertTrue(prefilter("Offre de stage : analyste private equity", F))

    def test_bank_address_alone_is_enough(self):
        self.assertTrue(prefilter("Le desk recrute ! CV à jean.dupont@ca-cib.com", F))
        self.assertFalse(prefilter("Contact: jean.dupont@example.com", F))

    def test_candidates_are_excluded(self):
        self.assertFalse(prefilter("Je recherche un stage en M&A pour janvier 2027", F))
        self.assertFalse(prefilter("Happy to announce that I joined the M&A team as an intern", F))


class Misc(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(norm("Stagiaire Banque Privée"), "stagiaire banque privee")

    def test_closed(self):
        rx = config()["scoring"]["closed_regex"]
        self.assertTrue(is_closed("//CLÔTURÉ\\\\ Stage M&A", rx))
        self.assertTrue(is_closed("EDIT : poste pourvu, merci à tous", rx))
        self.assertTrue(is_closed("Update: the position has been filled", rx))
        self.assertFalse(is_closed("Stage M&A, candidatures ouvertes jusqu'au 15/12", rx))

    def test_id_holds_the_publication_time(self):
        ms = int(time.time() * 1000) - 3_600_000
        pid = (ms << 22) | 123456
        self.assertAlmostEqual(posted_at(f"urn:li:activity:{pid}"), ms / 1000, places=3)
        self.assertEqual(posted_at("urn:li:activity:abc"), 0.0)

    def test_offer_key(self):
        a = offer_key({"company": "ODDO BHF", "team_or_role": "Stage Banquier Privé Junior"})
        b = offer_key({"company": "Oddo Bhf", "team_or_role": "stage banquier prive junior"})
        self.assertEqual(a, b)
        self.assertIsNone(offer_key({"company": "X", "team_or_role": ""}))

    def test_is_person(self):
        self.assertTrue(is_person("https://www.linkedin.com/in/jane/"))
        self.assertFalse(is_person("https://www.linkedin.com/company/acme/"))


if __name__ == "__main__":
    unittest.main()

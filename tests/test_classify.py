"""
Tests for the defence buyer rules, using real buyer names from TED.

Run from the project folder:
    python -m unittest discover -s tests -t . -v
"""

import unittest

from src.classify import (is_defence_buyer, is_military_status_security_force,
                          is_security_force_buyer)

DEFENCE = [
    "Ministerstvo obrany Slovenskej republiky",
    "Ministerstwo Obrony Narodowej",
    "Bundeswehr-Dienstleistungszentrum Köln",
    "SERVICE D'INFRASTRUCTURE DE LA DEFENSE ILE-DE-FRANCE",
    "MINISTERUL APARARII - UNITATEA MILITARA 02523",
    "Jefatura de Asuntos Económicos del Estado Mayor de la Defensa",
    "10 Wojskowy Szpital Kliniczny z Polikliniką",  # military hospital
    "Puolustusvoimat",
    "Swedish Defence Material Administration",
]

SECURITY_FORCES = [
    "MINISTERUL AFACERILOR INTERNE - UNITATEA MILITARA 0541 SINCA VECHE",
    "Jefatura de Asuntos Económicos de la Guardia Civil",
    "Military Unit 2142 (27th Border Guard Detachment) of the State Border",
    "Komenda Wojewódzka Policji w Rzeszowie",
]

NEITHER = [
    "Město Dobřany",          # Czech town; contained "obran" mid-word
    "Provincia di Crotone",
    "Sociálna poisťovňa",
]


class BuyerRuleTests(unittest.TestCase):

    def test_defence_buyers(self):
        for name in DEFENCE:
            with self.subTest(name=name):
                self.assertTrue(is_defence_buyer(name))
                self.assertFalse(is_security_force_buyer(name))

    def test_security_forces_are_not_defence(self):
        for name in SECURITY_FORCES:
            with self.subTest(name=name):
                self.assertTrue(is_security_force_buyer(name))
                self.assertFalse(is_defence_buyer(name))

    def test_only_military_status_forces_move_to_security(self):
        self.assertTrue(is_military_status_security_force(
            "Jefatura de Asuntos Económicos de la Guardia Civil"))
        self.assertTrue(is_military_status_security_force(
            "MINISTERUL AFACERILOR INTERNE - UNITATEA MILITARA 0541"))
        # an ordinary police buyer is not flagged at all
        self.assertFalse(is_military_status_security_force(
            "Komenda Wojewódzka Policji w Rzeszowie"))

    def test_unrelated_buyers(self):
        for name in NEITHER:
            with self.subTest(name=name):
                self.assertFalse(is_defence_buyer(name))
                self.assertFalse(is_security_force_buyer(name))


if __name__ == "__main__":
    unittest.main()

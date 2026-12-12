"""Jamais zero renfort par tour (regle dictee le 12/12/2026).

Dans aucun cas de figure un joueur ne finit son tour sans renfort : ni au
plafond de regiments, ni quand les universites convertissent tous ses
renforts en ecus. Il recoit alors au moins MIN_REINFORCEMENT_REGIMENTS_PER_TURN
regiment(s), poses en regiments.

Lancement, depuis le dossier "Jeux Strat" :
    python -m unittest tests.test_renfort_minimum -v
"""

import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from moteur import regles
from tests.test_universite_dernier_territoire import build_state


def total_regiments(state, player):
    return sum(t.regiments for t in state.territories if t.owner == player)


class TestRenfortMinimum(unittest.TestCase):
    def test_universites_partout_donnent_quand_meme_un_regiment(self):
        """Tous les territoires sous universite, sans capitale : 1 regiment."""
        for seed in range(50):
            state = build_state(owners=(0, 0, 1))
            regles.add_university(state, 0)
            regles.add_university(state, 1)
            before = total_regiments(state, 0)
            regles.grant_reinforcements(state, 0, random.Random(seed))
            self.assertGreaterEqual(total_regiments(state, 0) - before, 1)

    def test_plafond_atteint_donne_quand_meme_un_regiment(self):
        state = build_state(owners=(0, 0, 1))
        state.territories[0].regiments = regles.MAX_REINFORCEMENT_ELIGIBLE_REGIMENTS
        before = total_regiments(state, 0)
        report = regles.grant_reinforcements(state, 0, random.Random(0))
        self.assertEqual(report.kind, "plafond")
        self.assertEqual(total_regiments(state, 0) - before, regles.MIN_REINFORCEMENT_REGIMENTS_PER_TURN)

    def test_pas_de_supplement_quand_des_regiments_tombent_deja(self):
        """Sans universite, le minimum n'ajoute rien aux renforts normaux."""
        state = build_state(owners=(0, 0, 1))
        before = total_regiments(state, 0)
        report = regles.grant_reinforcements(state, 0, random.Random(0))
        self.assertNotIn("minimum garanti", report.message)
        self.assertEqual(total_regiments(state, 0) - before, 1)  # ceil(2/3)


class TestParadisFiscalUniversite(unittest.TestCase):
    def test_la_ville_en_paradis_fiscal_garde_ses_regiments(self):
        """Regle dictee le 12/12/2026 : pas de conversion sur la ville PF."""
        state = build_state(owners=(0, 0, 1))
        regles.add_university(state, 0)
        state.last_stand_bonus_players = {0}
        state.last_stand_bonus_territory = {0: {0}}
        alpha = state.territories[0]
        converti = regles.place_end_turn_reinforcement(state, alpha, 0)
        self.assertFalse(converti)
        self.assertEqual(alpha.regiments, 4)

    def test_une_autre_universite_du_joueur_pf_convertit_toujours(self):
        state = build_state(owners=(0, 0, 1))
        regles.add_university(state, 1)
        state.last_stand_bonus_players = {0}
        state.last_stand_bonus_territory = {0: {0}}
        self.assertTrue(regles.place_end_turn_reinforcement(state, state.territories[1], 0))


if __name__ == "__main__":
    unittest.main()

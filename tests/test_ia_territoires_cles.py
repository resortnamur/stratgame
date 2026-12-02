"""Les IA tiennent leurs territoires cles et se servent de la Forge de Dedale.

Regles dictees le 02/12/2026 :
- une IA defend ses territoires cles, par ordre d'importance : la capitale,
  puis les territoires +3, +5 ou a mine de diamant, puis ceux qui portent
  une merveille ;
- une IA maitresse de la Forge de Dedale jette les ponts gratuits qu'elle
  lui offre.

Lancement, depuis le dossier "Jeux Strat" :
    python -m unittest tests.test_ia_territoires_cles -v
"""

import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from moteur import ia
from moteur import mise_en_place
from moteur import regles

CARTES_DIR = Path(__file__).resolve().parents[1] / "cartes_sauvegardees"


def partie_neuve():
    fichiers = sorted(CARTES_DIR.glob("*.json"))
    if not fichiers:
        raise unittest.SkipTest("Aucune carte dans cartes_sauvegardees/.")
    with open(fichiers[0], "r", encoding="utf-8") as handle:
        carte = json.load(handle)
    return mise_en_place.nouvelle_partie(
        carte, num_players=4, ai_player_count=4, rng=random.Random(7),
    )


class Base(unittest.TestCase):
    def setUp(self):
        self.state = partie_neuve()
        self.cell_width = 1200.0 / self.state.cols
        self.cell_height = 620.0 / self.state.rows
        joueurs = [
            j for j in regles.get_active_players(self.state)
            if regles.is_ai_player(self.state, j)
            and not regles.is_commercial_city_player(self.state, j)
        ]
        self.ia, self.rival = joueurs[0], joueurs[1]
        self.state.current_player = self.ia
        self.state.turn_move_count = 0
        # Carte neutralisee : tout au rival, un regiment partout, aucun
        # bonus, aucune merveille ni mine qui fausserait l'importance.
        for terr in self.state.territories:
            terr.reinforcement_bonus = 1
            if terr.owner != self.ia:
                terr.owner = self.rival
            terr.regiments = 1
        self.state.wonder_territories.clear()
        self.state.precious_mineral_mine_ids.clear()
        self.state.fortress_territory_ids.clear()
        self.capitale_id = regles.get_active_regular_capital_id_for_player(self.state, self.ia)
        self.assertIsNotNone(self.capitale_id)
        for terr in self.state.territories:
            if terr.owner == self.ia and terr.id != self.capitale_id:
                terr.owner = self.rival
        self.capitale = self.state.territories[self.capitale_id]
        self.assertGreaterEqual(len(self.capitale.neighbors), 2)


class TestImportance(Base):
    def test_ordre_d_importance(self):
        self.assertEqual(regles.get_ai_territory_importance(self.state, self.capitale_id, self.ia), 3)
        voisin = self.state.territories[self.capitale.neighbors[0]]
        voisin.owner = self.ia
        self.assertEqual(regles.get_ai_territory_importance(self.state, voisin.id, self.ia), 0)
        voisin.reinforcement_bonus = 3
        self.assertEqual(regles.get_ai_territory_importance(self.state, voisin.id, self.ia), 2)
        voisin.reinforcement_bonus = 1
        self.state.precious_mineral_mine_ids.add(voisin.id)
        self.assertEqual(regles.get_ai_territory_importance(self.state, voisin.id, self.ia), 2)
        self.state.precious_mineral_mine_ids.clear()
        self.state.wonder_territories["daedalus_forge"] = voisin.id
        self.assertEqual(regles.get_ai_territory_importance(self.state, voisin.id, self.ia), 1)


class TestAttaques(Base):
    def test_la_capitale_ne_se_vide_pas_face_a_un_second_voisin(self):
        a, b = self.capitale.neighbors[0], self.capitale.neighbors[1]
        self.capitale.regiments = 20
        self.state.territories[a].regiments = 5
        self.state.territories[b].regiments = 5
        self.assertIsNone(ia.find_ai_attack(self.state, random.Random(1)))

    def test_elle_attaque_quand_plus_rien_ne_la_menace_ensuite(self):
        a = self.capitale.neighbors[0]
        self.capitale.regiments = 20
        self.state.territories[a].regiments = 5
        move = ia.find_ai_attack(self.state, random.Random(1))
        self.assertIsNotNone(move)
        src, dst, _total = move
        self.assertEqual((src.id, dst.id), (self.capitale_id, a))


class TestRenforts(Base):
    def test_les_mercenaires_vont_d_abord_a_la_capitale_menacee(self):
        voisin = next(
            self.state.territories[n] for n in self.capitale.neighbors
        )
        voisin.owner = self.ia
        voisin.regiments = 1
        # L'ordinaire est plus menace que la capitale, mais la capitale passe avant.
        for n in voisin.neighbors:
            terr = self.state.territories[n]
            if terr.owner == self.rival:
                terr.regiments = 30
        ennemi = next(
            self.state.territories[n] for n in self.capitale.neighbors
            if self.state.territories[n].owner == self.rival
        )
        ennemi.regiments = max(ennemi.regiments, 6)
        self.capitale.regiments = 1
        besoin = regles.get_ai_garrison_deficit(self.state, self.capitale, self.ia)
        self.assertGreater(besoin, 0)
        regles.add_regular_ai_mercenaries(
            self.state, [self.capitale, voisin], besoin, random.Random(3),
        )
        self.assertEqual(regles.get_ai_garrison_deficit(self.state, self.capitale, self.ia), 0)


class TestDeplacements(Base):
    def test_la_fin_de_tour_regarnit_la_capitale(self):
        voisin = self.state.territories[self.capitale.neighbors[0]]
        voisin.owner = self.ia
        voisin.regiments = 12
        ennemi = self.state.territories[self.capitale.neighbors[1]]
        ennemi.owner = self.rival
        ennemi.regiments = 4  # peut lancer 3 regiments
        self.capitale.regiments = 1
        avant = self.capitale.regiments
        report = ia.execute_ai_move_phase(self.state, random.Random(2))
        self.assertIsNotNone(report)
        self.assertTrue(report.defended)
        self.assertGreaterEqual(self.capitale.regiments, avant + 3)

    def test_la_concentration_offensive_ne_puise_pas_dans_la_capitale(self):
        self.capitale.regiments = 10
        ennemi = self.state.territories[self.capitale.neighbors[0]]
        ennemi.regiments = 6  # la capitale doit garder 6 regiments
        garde = regles.get_ai_garrison_target(self.state, self.capitale, self.ia)
        self.assertEqual(ia.get_ai_movable_regiments(self.state, self.capitale), 10 - garde)


class TestForge(Base):
    def _forge_avec_ponts(self):
        for terr in self.state.territories:
            if regles.count_buildable_bridges_from_territory(
                self.state, terr.id, self.cell_width, self.cell_height,
            ) > 0 and terr.id != self.capitale_id:
                return terr
        self.skipTest("Aucun pont constructible sur cette carte.")

    def test_l_ia_jette_un_pont_gratuit_vers_une_proie(self):
        forge = self._forge_avec_ponts()
        forge.owner = self.ia
        forge.regiments = 10
        self.state.wonder_territories["daedalus_forge"] = forge.id
        argent = self.state.player_money.get(self.ia, 0)
        avant = set(self.state.bridge_links)
        messages = regles.build_ai_forge_bridges(
            self.state, self.ia, self.cell_width, self.cell_height,
        )
        self.assertTrue(messages)
        nouveaux = set(self.state.bridge_links) - avant
        self.assertTrue(nouveaux)
        self.assertTrue(all(forge.id in pont for pont in nouveaux))
        self.assertEqual(self.state.player_money.get(self.ia, 0), argent)

    def test_jamais_vers_un_adversaire_plus_fort(self):
        forge = self._forge_avec_ponts()
        forge.owner = self.ia
        forge.regiments = 3
        self.state.wonder_territories["daedalus_forge"] = forge.id
        for terr in self.state.territories:
            if terr.owner == self.rival:
                terr.regiments = 10
        self.assertEqual(
            regles.choose_ai_forge_bridge_targets(
                self.state, self.ia, self.cell_width, self.cell_height,
            ),
            [],
        )

    def test_le_tour_ia_construit_les_ponts(self):
        forge = self._forge_avec_ponts()
        forge.owner = self.ia
        forge.regiments = 10
        self.state.wonder_territories["daedalus_forge"] = forge.id
        avant = len(self.state.bridge_links)
        regles.execute_ai_economic_actions(
            self.state, self.ia, random.Random(4), self.cell_width, self.cell_height,
        )
        self.assertGreater(len(self.state.bridge_links), avant)


if __name__ == "__main__":
    unittest.main()

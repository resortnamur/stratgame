"""Regle dictee le 15/11/2026, sur le mode paradis fiscal.

En paradis fiscal, un joueur ne perd pas un territoire a cause d'une
revolte, d'une trahison, ni du Trone des Ralliements. Par aucun moyen, en
fait, sauf la conquete militaire.

Lancement, depuis le dossier "Jeux Strat" :
    python -m unittest tests.test_pf_territoires_inviolables -v
"""

import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from moteur import achats
from moteur import mise_en_place
from moteur import regles

CARTES_DIR = Path(__file__).resolve().parents[1] / "cartes_sauvegardees"


def partie_neuve():
    for chemin in sorted(CARTES_DIR.glob("*.json")):
        try:
            carte = json.loads(chemin.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(carte, dict) and carte.get("territories"):
            return mise_en_place.nouvelle_partie(
                carte, num_players=4, ai_player_count=0, rng=random.Random(11),
            )
    raise unittest.SkipTest("Aucune carte exploitable dans cartes_sauvegardees/.")


def passer_en_paradis_fiscal(state, player, territoires_rendus=5):
    """Passe le joueur en paradis fiscal, puis lui rend quelques territoires.

    Un bastion a un seul territoire est deja protege par la regle du
    dernier territoire : pour eprouver la nouvelle regle, il faut un
    paradis fiscal qui possede plusieurs territoires.
    """
    possedes = [terr for terr in state.territories if terr.owner == player]
    assert possedes, "le joueur ne possede rien"
    bastion = possedes[0]
    voisin = next(
        terr.owner for terr in state.territories
        if terr.owner not in (player, state.onu_player_id)
    )
    for terr in possedes[1:]:
        terr.owner = voisin
    regles.activate_last_stand_bonus_if_needed(state, player)
    assert regles.is_tax_haven_player(state, player)
    rendus = [terr for terr in possedes[1:]][:territoires_rendus]
    for terr in rendus:
        terr.owner = player
    return bastion, rendus, voisin


class TerritoiresInviolables(unittest.TestCase):
    def setUp(self):
        self.state = partie_neuve()
        self.pf = 0
        self.bastion, self.rendus, self.voisin = passer_en_paradis_fiscal(
            self.state, self.pf,
        )
        self.state.current_player = self.voisin
        self.state.phase = "playing"

    def test_le_joueur_est_protege_et_possede_plusieurs_territoires(self):
        self.assertTrue(regles.is_tax_haven_protected_player(self.state, self.pf))
        self.assertGreater(
            regles.count_player_territories_fast(self.state, self.pf), 1,
        )
        for terr in self.rendus:
            self.assertTrue(
                regles.is_tax_haven_protected_territory(self.state, terr.id)
            )

    def test_aucun_bloc_a_perdre_pour_revolte_trahison_revolution_chaos(self):
        # Revolte, trahison, revolution generale, chaos mondial et sanction
        # ONU passent tous par ce tirage.
        self.assertEqual(
            regles.choose_owned_contiguous_block(
                self.state, self.pf, 3, random.Random(7),
            ),
            [],
        )

    def test_revolte_financee_refusee(self):
        cible = self.rendus[0]
        self.state.player_money[self.voisin] = 10_000
        resultat = achats.financer_revolte(self.state, cible, random.Random(5))
        self.assertFalse(resultat.ok)
        self.assertIn("paradis fiscal", resultat.message)
        self.assertEqual(cible.owner, self.pf)

    def test_le_trone_des_ralliements_ne_rallie_pas_chez_lui(self):
        cibles = regles.get_rally_throne_target_ids(self.state, self.voisin)
        for terr in [self.bastion] + self.rendus:
            self.assertNotIn(terr.id, cibles)

    def test_corruption_refusee_meme_hors_capitale(self):
        cible = self.rendus[0]
        motif = achats.refus_corruption(self.state, cible)
        self.assertIsNotNone(motif)
        self.assertIn("paradis fiscal", motif)

    def test_annexion_culturelle_impossible(self):
        cible = self.rendus[0]
        self.assertIsNone(
            regles.annex_territory_by_culture(self.state, cible.id, self.voisin)
        )
        self.assertEqual(cible.owner, self.pf)

    def test_pas_de_scission_de_palier(self):
        self.assertIsNone(
            regles.split_empire_after_milestone(
                self.state, self.pf, random.Random(3),
            )
        )

    def test_onu_ne_fige_pas_un_territoire_du_paradis_fiscal(self):
        cible = self.rendus[0]
        self.assertFalse(
            regles.convert_territory_to_sanctuary(self.state, cible.id)
        )
        self.assertEqual(cible.owner, self.pf)

    def test_sanction_onu_sans_perte(self):
        message = regles.trigger_sanctuary_annexation_event(
            self.state, self.pf, random.Random(2),
        )
        self.assertIn("paradis fiscal", message)

    def test_la_sedition_epargne_tous_ses_territoires(self):
        avant = {
            terr.id for terr in self.state.territories if terr.owner == self.pf
        }

        class DeTruque:
            def randint(self, a, b):
                return 1

            def random(self):
                return 0.0

            def choice(self, suite):
                suite = list(suite)
                return suite[0] if suite else None

        regles.maybe_trigger_sedition_at_end_of_turn(self.state, DeTruque())
        apres = {
            terr.id for terr in self.state.territories if terr.owner == self.pf
        }
        self.assertTrue(avant.issubset(apres))

    def test_la_conquete_militaire_reste_le_seul_moyen(self):
        """Controle a l'envers : les armes, elles, passent toujours."""
        couple = None
        for terr in self.state.territories:
            if terr.owner != self.pf:
                continue
            for voisin_id in terr.neighbors:
                autre = self.state.territories[voisin_id]
                if autre.owner not in (self.pf, self.state.onu_player_id) and autre.owner >= 0:
                    couple = (autre, terr)
                    break
            if couple:
                break
        if couple is None:
            self.skipTest("Aucun territoire du paradis fiscal n'est frontalier.")
        src, dst = couple
        rng = random.Random(1)
        for _ in range(400):
            if dst.owner != self.pf:
                break
            src.regiments = 10
            dst.regiments = 1
            regles.resolve_attack_once(self.state, src, dst, rng)
        self.assertNotEqual(dst.owner, self.pf)


if __name__ == "__main__":
    unittest.main()

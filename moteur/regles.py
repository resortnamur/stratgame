"""Regles pures du jeu, operant sur GameState (etape 1b de la migration).

Chaque fonction est le miroir fidele d'une methode de x45.py (GraphicalGame),
transposee en fonction de module prenant l'etat en premier argument. Cette
premiere tranche couvre les *sanitisations executees au chargement d'une
sauvegarde* (x45 : fin de ``apply_saved_game_state``), afin que la parite
moteur/x45 devienne totale.

Points de fidelite :
- ``sanitize_after_load`` reproduit exactement la sequence x45 (lignes
  1506-1518), y compris la mise en attente du statut paradis fiscal pendant
  ``sanitize_economy_state`` puis sa restauration avant
  ``refresh_last_stand_bonus_state``.
- ``get_commercial_city_capital_id`` reprend la version *avec* mise en cache
  de x45 (a la difference de la variante de lecture seule de etat.py), car les
  sanitisations dependent de cet effet de bord.
- Les mecaniques abandonnees (vassaux) restent des coquilles vides, comme
  dans x45.
- L'aleatoire est injectable via ``rng`` (module ``random`` par defaut) pour
  permettre des tests deterministes et, plus tard, un serveur reproductible.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from functools import cmp_to_key
from typing import Dict, List, Optional, Set, Tuple

from .etat import GameState, MAX_REPLAY_SNAPSHOTS, Territory, sanitize_major_event_modal

# ----------------------------------------------------------------------
# Constantes de regles (miroir des attributs de classe de x45)
# ----------------------------------------------------------------------

MAX_CULTURAL_CENTERS_PER_TERRITORY = 1
# La ruine que laisse un centre culturel detruit : un rendement fixe, sans
# rapport avec les voisins du territoire ni avec l'anciennete du batiment.
RUIN_INCOME = 20
RUIN_CULTURE = 5
INITIAL_CAPITAL_REGIMENTS = 6

RELIGIONS = [
    {"name": "Auralis", "symbol": "A*", "color": (244, 208, 63)},
    {"name": "Noctyra", "symbol": "N)", "color": (165, 105, 189)},
    {"name": "Veridia", "symbol": "V^", "color": (88, 214, 141)},
    {"name": "Pyronis", "symbol": "P!", "color": (236, 112, 99)},
    {"name": "Mareon", "symbol": "M~", "color": (84, 153, 199)},
    {"name": "Elyrion", "symbol": "E+", "color": (174, 235, 255)},
    {"name": "Solmyre", "symbol": "S#", "color": (255, 170, 80)},
]
WONDER_RELIGION_ID = 5
SECOND_WONDER_RELIGION_ID = 6
# Les deux religions conquerantes recouvrent toutes les autres, mais
# jamais l'une l'autre : chacune est le seul rempart contre sa jumelle.
WONDER_RELIGION_IDS = (WONDER_RELIGION_ID, SECOND_WONDER_RELIGION_ID)
WONDER_RELIGION_SOURCES = {
    WONDER_RELIGION_ID: "elyrion_sanctuary",
    SECOND_WONDER_RELIGION_ID: "solmyre_oracle",
}
WONDER_DEFINITIONS = {
    "elyrion_sanctuary": {
        "name": "Sanctuaire d'Elyrion",
        "effect": "Fonde Elyrion, religion conquerante liee au territoire",
        "kind": "science",
    },
    "thousand_voices_theatre": {
        "name": "Theatre des Mille Voix",
        "effect": "Double la culture de son controleur",
        "kind": "science",
    },
    "atlas_observatory": {
        "name": "Observatoire d'Atlas",
        "effect": "Double la science effective de son controleur",
        "kind": "science",
    },
    "golden_pact_palace": {
        "name": "Palais du Pacte d'Or",
        "effect": "Fait de son controleur l'unique allie de la Cite commercante",
        "kind": "science",
    },
    # Merveilles culturelles : memes regles d'exclusivite (une seule
    # merveille par territoire, chaque merveille unique sur la carte),
    # mais debloquees par la culture plutot que par la science.
    "ivory_rampart": {
        "name": "Rempart d'Ivoire",
        "effect": "Protege ce territoire de toute attaque des joueurs IA",
        "kind": "culture",
    },
    "croesus_fountain": {
        "name": "Fontaine de Cresus",
        "effect": "Multiplie par 5 l'argent produit par ce territoire",
        "kind": "culture",
    },
    "aurelia_capitol": {
        "name": "Capitole d'Aurelia",
        "effect": "Donne aussitot le statut de nation si la capitale de son proprietaire s'y trouve, sans aucune autre condition",
        "kind": "culture",
    },
    "daedalus_forge": {
        "name": "Forge de Dedale",
        "effect": "Ponts construits ou detruits gratuitement depuis ce territoire",
        "kind": "culture",
    },
    # Merveilles tardives : ni science ni culture requises, mais elles
    # n'apparaissent qu'au tour LATE_WONDER_FIRST_TURN, et leur prix
    # depend de qui les batit (cf. get_wonder_cost).
    "solmyre_oracle": {
        "name": "Oracle de Solmyre",
        "effect": "Fonde Solmyre, seconde religion conquerante ; seule Elyrion lui resiste",
        "kind": "late",
    },
    "kaleth_gardens": {
        "name": "Jardins de Kaleth",
        "effect": "Rapporte chaque tour 50 points de culture et 50 ecus a son controleur",
        "kind": "late",
    },
    "selene_dome": {
        "name": "Dome de Selene",
        "effect": "Protege des missiles tous les territoires de son controleur",
        "kind": "late",
    },
    "orvane_oath": {
        "name": "Serment d'Orvane",
        "effect": "Le prochain joueur ne en cours de partie devient l'allie definitif de son controleur. Sans effet s'il ne reste que deux joueurs IA sur la carte",
        "kind": "late",
    },
    # Merveilles des IA : n'importe qui les batit, au prix ordinaire de
    # WONDER_COST, mais leur effet ne joue qu'entre les mains d'une IA. Un
    # humain qui en prend une la retire du jeu sans rien en tirer — c'est
    # tout ce qu'il peut en faire, et c'est deja beaucoup. Aucun seuil de
    # science ni de culture : chacune s'ouvre a son tour ("first_turn").
    "vorlan_chancellery": {
        "name": "Chancellerie de Vorlan",
        "effect": "Chaque tour, une chance sur cinq que son controleur IA integre une IA voisine",
        "kind": "ia",
        "first_turn": 12,
    },
    "threl_bank": {
        "name": "Banque de Threl",
        "effect": "Son controleur IA ne perd rien dans un crash ni dans une crise boursiere",
        "kind": "ia",
        "first_turn": 24,
    },
    "obsidian_rampart": {
        "name": "Rempart d'Obsidienne",
        "effect": "Protege ce territoire de toute attaque des joueurs humains",
        "kind": "ia",
        "first_turn": 36,
    },
    "thyr_conclave": {
        "name": "Conclave de Thyr",
        "effect": (
            "Chaque tour, une chance sur dix que son controleur IA integre une IA "
            "voisine ; aucune revolte, revolution ni trahison ne l'atteint"
        ),
        "kind": "ia",
        "first_turn": 32,
    },
    # La merveille a part : un chantier de cinq versements, ouvert a tous a
    # partir du tour APOCALYPSE_FIRST_TURN, et qui eteint le monde quand il
    # s'acheve. Elle n'a pas de famille commune avec les autres : son "kind"
    # lui est propre (cf. is_apocalypse_wonder_type).
    "apocalypse_seal": {
        "name": "Sceau de l'Apocalypse",
        "effect": (
            "Plonge le monde dans un age de tenebres : culture, science et revenus "
            "divises par 10 pour tous, ressources +5 et mines de minerais precieux "
            "eteintes. Son territoire rapporte 5 renforts et 100 ecus par tour"
        ),
        "kind": "apocalypse",
        "first_turn": 60,
    },
    # Les deux merveilles d'apres la fin du monde : rien ne les ouvre tant que
    # le Sceau n'est pas ferme. Elles ne rendent pas plus qu'un gisement
    # ordinaire — mais un gisement que le temps n'epuise jamais, dans un monde
    # ou plus aucun ne repousse.
    "cinder_bastion": {
        "name": "Bastion de Cendres",
        "effect": (
            "Donne a ce territoire 5 renforts par tour, a jamais, pour qui le controle"
        ),
        "kind": "post_apocalypse",
    },
    "diamond_chasm": {
        "name": "Gouffre de Diamant",
        "effect": (
            "Rapporte chaque tour 100 ecus, a jamais, a qui controle ce territoire"
        ),
        "kind": "post_apocalypse",
    },
}

# Le Sceau de l'Apocalypse. Cinq versements de WONDER_COST sur un meme
# territoire, un par tour comme toute merveille : le chantier est donc
# visible cinq tours durant, et chaque versement est annonce a tout le monde
# (cf. advance_apocalypse_site). Le premier qui acheve efface les chantiers
# des autres, sans rien leur rendre.
APOCALYPSE_FIRST_TURN = 60
APOCALYPSE_STAGES = 5
# Plafond de merveilles qu'un joueur peut BATIR sur toute la partie, pour
# freiner un joueur dominant. C'est la construction qui est comptee, pas la
# possession : une merveille perdue ne rend pas de place, une merveille
# conquise n'en prend pas. Le Sceau de l'Apocalypse compte pour une, au
# versement qui le ferme. Mais le Sceau et les merveilles post-apocalypse
# echappent au plafond : toujours constructibles (cf.
# is_exempt_from_wonder_build_limit).
MAX_WONDERS_BUILT_PER_PLAYER = 5
# L'age de tenebres : tout ce qui se compte est divise par dix. La science
# deja acquise l'est une fois, seche, au moment ou le sceau se ferme ; la
# culture, la science et les revenus le sont ensuite a chaque tour.
APOCALYPSE_DIVISOR = 10
# Ce que le territoire du sceau rend a son proprietaire, et qui echappe a la
# division : un montant fixe, comme les mines et les ruines.
APOCALYPSE_TERRITORY_INCOME = 100
APOCALYPSE_TERRITORY_REINFORCEMENT_BONUS = 5

# Les deux merveilles d'apres la fin du monde, a 300 ecus comme les autres :
# un gisement +5 et une mine de diamant, mais perpetuels. Elles echappent aux
# vingt tours des ressources tardives et, pour la mine, a la division par dix.
POST_APOCALYPSE_REINFORCEMENT_BONUS = 5
POST_APOCALYPSE_MINE_INCOME = 100
# Les territoires dont le +5 ne s'epuise pas : ni rotation, ni compteur de
# duree de vie. Le Sceau les a ouverts, le Bastion de Cendres les continue.
PERMANENT_BONUS_5_WONDERS = {
    "apocalypse_seal": APOCALYPSE_TERRITORY_REINFORCEMENT_BONUS,
    "cinder_bastion": POST_APOCALYPSE_REINFORCEMENT_BONUS,
}

# Le tirage de la Chancellerie de Vorlan : une chance sur cinq, a chaque tour
# de jeu, d'integrer une IA voisine. Le tirage n'a lieu que si la merveille
# est batie, tenue par une IA, et qu'une IA la touche — sans quoi rien n'est
# tire, et la suite du hasard de la partie reste inchangee.
AI_WONDER_INTEGRATION_DENOMINATOR = 5
# Le Conclave de Thyr fait la meme chose, deux fois moins souvent, et met en
# plus son controleur a l'abri des revoltes. Les deux ne se cumulent jamais :
# qui tient la Chancellerie ne tire rien du Conclave (cf.
# get_ai_integration_wonder_controller).
FIRST_CHANCELLERY_WONDER = "vorlan_chancellery"
SECOND_CHANCELLERY_WONDER = "thyr_conclave"
THYR_INTEGRATION_DENOMINATOR = 10
AI_INTEGRATION_WONDERS = (
    (FIRST_CHANCELLERY_WONDER, AI_WONDER_INTEGRATION_DENOMINATOR),
    (SECOND_CHANCELLERY_WONDER, THYR_INTEGRATION_DENOMINATOR),
)
# En dessous de trois joueurs IA sur la carte, les chancelleries se taisent :
# la derniere IA face a l'integrateur ne se fait pas avaler sans combat.
AI_INTEGRATION_MIN_AI_PLAYERS = 3
# Meme seuil pour le Serment d'Orvane : a deux joueurs IA, l'allie
# definitif n'en est plus un.
ETERNAL_ALLY_MIN_AI_PLAYERS = 3
# Un palier ne scinde pas un empire de moins de trois territoires.
MILESTONE_SPLIT_MIN_TERRITORIES = 3

AI_PROFILES = ["standard", "aggressive", "defensive", "variable"]

CAPITAL_INCOME_MULTIPLIER = 10
NATION_INCOME_DIVISOR = 10
PRECIOUS_MINERAL_MINE_INCOME = 100
RELIGIOUS_INCOME_BONUS_PER_TERRITORY = 2
RELIGIOUS_REINFORCEMENT_TERRITORIES_PER_BONUS = 3
# Victoire culturelle : ecraser la culture de tous ses rivaux. Le rapport ne
# suffit pas — un adversaire a zero rendrait la victoire immediate — d'ou le
# plancher de culture a atteindre en plus.
CULTURE_VICTORY_RATIO = 20
AI_CULTURE_VICTORY_RATIO = 10
CULTURE_VICTORY_MIN_POINTS = 100
# Menaces de victoire : ce qui vaut d'etre signale, et ce qui vaut qu'on
# tire la sonnette d'alarme. Les petits comptes (dores, lieux sacres) se
# jugent au nombre qui manque, les grands au chemin parcouru.
VICTORY_THREAT_TERRITORY_MARGIN = 3
VICTORY_THREAT_GOLDEN_MARGIN = 1
VICTORY_THREAT_HOLY_SITE_MARGIN = 1
VICTORY_THREAT_IMMINENT_RATIO = 0.9
VICTORY_THREAT_NOTICE_RATIO = 0.65
# Victoire scientifique : exactement la meme mecanique que la culture.
SCIENCE_VICTORY_RATIO = 20
AI_SCIENCE_VICTORY_RATIO = 10
SCIENCE_VICTORY_MIN_POINTS = 100
# Victoire religieuse : part de la carte que la foi du joueur doit couvrir.
# Trois quarts pour tout le monde. Les neuf dixiemes exiges autrefois des
# joueurs humains etaient hors d'atteinte des qu'une religion conquerante
# (nee d'une merveille) commencait a recouvrir les religions nationales :
# l'objectif religieux pouvait ne jamais tomber, et comme il n'y a plus qu'un
# objectif en cours a la fois, il aurait fige la partie.
NATIONAL_RELIGION_VICTORY_RATIO = 0.75
AI_NATIONAL_RELIGION_VICTORY_RATIO = 0.75
MAX_REINFORCEMENTS_PER_TURN = 10
MAX_REINFORCEMENT_ELIGIBLE_REGIMENTS = 120
MAX_REINFORCEMENT_ELIGIBLE_REGIMENTS_WITH_BONUS_5 = 200
# Regle dictee le 12/12/2026 : dans aucun cas de figure un joueur ne finit son
# tour sans renfort. Plafond de regiments atteint, colonisation, renforts tous
# convertis en ecus par les universites : il recoit malgre tout au moins ce
# nombre de regiments, poses en regiments (jamais convertis).
MIN_REINFORCEMENT_REGIMENTS_PER_TURN = 1
AI_REINFORCEMENT_BONUS_STAGES = (
    (33, 1),
    (41, 2),
    (49, 3),
    (57, 4),
    (65, 5),
)
MAX_END_TURN_MOVES = 5
EXPANDED_END_TURN_MOVES = 10
EXPANDED_END_TURN_MOVE_TERRITORY_THRESHOLD = 10
SCIENCE_ATTACK_4_DICE_THRESHOLD = 500
CULTURE_ADVANTAGE_THRESHOLD = 15
SPECIAL_CAPTURE_LIMIT = 3
TAX_HAVEN_LOSS_TERRITORY_THRESHOLD = 10
AI_NATION_SUBMISSION_DENOMINATOR = 100
NATION_MIN_TERRITORIES = 10
NATION_QUALIFICATION_DELAY_TURNS = 10
NATION_CAPITAL_LOSS_DELAY_TURNS = 10
# Une masse de terre de moins de dix territoires est une ile isolee : une IA
# qui y garde sa capitale ne pourra jamais former son bloc national, elle
# cherche donc a demenager sur un continent des qu'elle y possede un
# territoire (meme seuil que NATION_MIN_TERRITORIES : c'est la meme raison).
AI_MAINLAND_MIN_TERRITORIES = 10
ALLIANCE_DURATION_TURNS = 10
AI_NATION_ALLIANCE_DENOMINATOR = 20
AI_MOBILIZATION_DENOMINATOR = 100
# Une forteresse pour la capitale, puis une par tranche de territoires : les
# IA fortifient leurs frontieres chaudes au lieu de s'arreter a un seul mur.
AI_TERRITORIES_PER_FORTRESS = 5
# Meme logique pour le savoir : les universites et les centres culturels ne
# sont plus limites a un par bloc national. Le quota grandit avec l'empire,
# ce qui ouvre aux IA les paliers de science (missiles, quatrieme de) et les
# annexations culturelles jusque-la hors de leur portee.
AI_TERRITORIES_PER_KNOWLEDGE_BUILDING = 4
# Ces batiments supplementaires se paient sur le superflu : l'IA n'en achete
# un que si sa caisse couvre aussi cette reserve, gardee pour les mercenaires.
# Sans cela elle developperait son savoir en desarmant ses frontieres.
AI_DEVELOPMENT_SURPLUS_RESERVE = 200
MISSILE_COST = 200
SCIENCE_MISSILE_THRESHOLD = 50
SCIENCE_MISSILE_RANGE_THRESHOLD = 100
SCIENCE_MISSILE_TOTAL_THRESHOLD = 200
# Les IA ouvrent le premier palier plus tot que la boutique humaine. Leur
# science monte lentement — elles batissent peu d'universites, et une
# universite neuve ne rapporte qu'un point par tour : avec les 50 points de
# la boutique, aucune IA n'etait armee avant le tour 35 et le premier tir
# tombait vers le tour 41, apres la fin de la plupart des parties. La portee
# (100) et la pleine puissance (200) restent au meme prix pour tout le monde.
AI_SCIENCE_MISSILE_THRESHOLD = 30
# Cinq centimetres sur un ecran standard (96 dpi), mesures comme les
# distances des expeditions maritimes et des ponts.
MISSILE_RANGE_PX = 190.0
# Doctrine missile des IA. Le tir vise les humains et eux seuls, coute cher
# et ne se decide pas a la legere : rien avant le tour AI_MISSILE_FIRST_TURN,
# jamais deux tirs a moins de AI_MISSILE_COOLDOWN_TURNS d'intervalle, une
# chance sur AI_MISSILE_DENOMINATOR quand toutes les conditions sont reunies,
# et jamais sur une garnison de moins de AI_MISSILE_MIN_TARGET_REGIMENTS
# regiments (200 ecus sont mieux places ailleurs). Ces quatre valeurs sont
# celles de l'equilibre : chaque doctrine a les siennes (AI_DOCTRINE_SETTINGS).
AI_MISSILE_FIRST_TURN = 12
AI_MISSILE_COOLDOWN_TURNS = 3
AI_MISSILE_DENOMINATOR = 2
AI_MISSILE_MIN_TARGET_REGIMENTS = 5
# Ecart minimal, sur le score de menace, pour qu'un joueur soit designe
# comme la cible prioritaire de toutes les IA. En dessous, personne ne se
# detache assez et chaque IA garde sa logique d'opportunite.
AI_MENACE_LEAD_MARGIN = 25
# Epargne dirigee : le magot qu'une IA garde de cote pour ses operations
# speciales au lieu de tout convertir en mercenaires. Elle ne le constitue
# que si elle peut s'en servir (science du missile atteinte, un humain
# encore en jeu) — sinon ce serait de l'argent mort.
AI_SPECIAL_OPERATIONS_RESERVE = MISSILE_COST
# Doctrines des IA : la seconde moitie de leur caractere. Le profil
# (AI_PROFILES) dit comment elles se battent ; la doctrine dit ou passe leur
# argent, ce qui les rendait jusqu'ici presque interchangeables. Elle se
# deduit du numero de joueur : stable d'un bout a l'autre de la partie,
# lisible dans la liste des sieges, et sans rien a stocker — les
# sauvegardes existantes la retrouvent sans conversion.
#
# L'ordre compte cinq entrees pour quatre profils : les deux cycles se
# decalent, si bien que « agressive » n'est pas toujours artificier.
AI_DOCTRINES_ORDER = (
    "equilibre", "artificier", "batisseur", "conquerant", "equilibre",
)
AI_DOCTRINE_SETTINGS = {
    # L'equilibre est le comportement historique : il sert de reference.
    "equilibre": {
        "territories_per_fortress": 5,
        "territories_per_knowledge_building": 4,
        "development_reserve": 200,
        # Une usine, un aeroport ou un port par territoire controle (un sur
        # deux pour le conquerant), et la part du revenu mise de cote pour le
        # prochain chantier au lieu de partir en mercenaires.
        "territories_per_industry": 1,
        "construction_savings_percent": 50,
        "war_chest": MISSILE_COST,
        "fires_missiles": True,
        "missile_denominator": 2,
        "missile_cooldown_turns": 3,
        "missile_min_target_regiments": 5,
    },
    # L'artificier mise tout sur la science : elle lui donne la portee et la
    # puissance de ses missiles, qu'il tire des que la rampe est libre, sur
    # des garnisons que les autres jugent trop maigres. Il garde le double du
    # prix d'un tir en caisse — de quoi enchainer.
    "artificier": {
        "territories_per_fortress": 6,
        "territories_per_knowledge_building": 3,
        "development_reserve": 200,
        "territories_per_industry": 1,
        "construction_savings_percent": 50,
        "war_chest": 2 * MISSILE_COST,
        "fires_missiles": True,
        "missile_denominator": 1,
        "missile_cooldown_turns": 2,
        "missile_min_target_regiments": 3,
    },
    # Le batisseur met son argent dans les murs, les universites et les
    # centres culturels. Il gagne par la science ou la culture, pas par les
    # armes — mais c'est justement lui qui ouvre le palier missile le
    # premier, et il garde desormais de quoi tirer un coup : a contrecoeur,
    # rarement, jamais pour ouvrir une offensive.
    "batisseur": {
        "territories_per_fortress": 3,
        "territories_per_knowledge_building": 3,
        "development_reserve": 100,
        "territories_per_industry": 1,
        "construction_savings_percent": 75,
        "war_chest": MISSILE_COST,
        "fires_missiles": True,
        "missile_denominator": 3,
        "missile_cooldown_turns": 4,
        "missile_min_target_regiments": 6,
    },
    # Le conquerant ne croit qu'aux regiments : batiments au minimum, tout
    # le reste en mercenaires, ses piles sont enormes. Il met tout de meme de
    # cote le prix d'un tir, mais 200 ecus valent deux mercenaires a ses yeux :
    # il tire le plus rarement de tous, et seulement sur une grosse garnison —
    # celle qu'il compte assaillir dans la foulee.
    "conquerant": {
        "territories_per_fortress": 8,
        "territories_per_knowledge_building": 8,
        "development_reserve": 400,
        "territories_per_industry": 2,
        "construction_savings_percent": 25,
        "war_chest": MISSILE_COST,
        "fires_missiles": True,
        "missile_denominator": 4,
        "missile_cooldown_turns": 5,
        "missile_min_target_regiments": 8,
    },
}
SEDITION_DENOMINATOR = 50000
SUBMITTED_TERRITORY_INSTABILITY_DENOMINATOR = 40
SUBMITTED_TERRITORY_INTEGRATION_DELAY_TURNS = 20
# Ressources tardives : trois de chaque sorte, et pas une de plus. Chacune
# s'epuise au bout de LATE_RESOURCE_LIFETIME_TURNS tours et reapparait
# aussitot sur un autre territoire tire au hasard : le compte reste constant,
# mais aucune position n'est acquise pour toujours.
BONUS_5_SPAWN_TURNS = (35, 43, 51)
PRECIOUS_MINERAL_MINE_SPAWN_TURNS = (37, 45, 53)
LATE_RESOURCE_LIFETIME_TURNS = 20
# Plafond par sorte. Il vaut aussi pour les parties commencees sous
# l'ancienne regle (quatre gisements) : le surnombre n'est pas remplace
# quand il s'epuise, la partie retombe d'elle-meme a trois.
LATE_RESOURCE_TARGET_COUNT = 3
BRIDGE_SPAWN_DENOMINATOR = 20
BRIDGE_COLLAPSE_DENOMINATOR = 30
# Version simplifiee : les forteresses ne s'achetent plus, elles ne peuvent
# donc que disparaitre (detruites apres trois captures). Une chance sur
# SIMPLE_FORTRESS_SPAWN_DENOMINATOR par tour global en repose une, tant qu'il
# en reste moins de SIMPLE_FORTRESS_TARGET_COUNT sur la carte.
SIMPLE_FORTRESS_TARGET_COUNT = 5
SIMPLE_FORTRESS_SPAWN_DENOMINATOR = 6
BRIDGE_MAX_LENGTH_PX = 76.0
# Expeditions maritimes : de a 64 faces tire a la traversee. Chaque palier
# de distance (en pixels de la carte logique 1200x620) donne le nombre de
# faces qui coutent 25/50/75/100 % de la flotte ; le reste des 64 faces
# laisse la traversee indemne. None = au-dela du dernier seuil.
EXPEDITION_DIE_FACES = 64
EXPEDITION_LOSS_PERCENTS = (25, 50, 75, 100)
EXPEDITION_RISK_TIERS = (
    (100.0, (16, 8, 4, 2)),
    (300.0, (20, 12, 8, 4)),
    (800.0, (32, 16, 8, 4)),
    (None, (32, 16, 8, 8)),
)
EXPEDITION_MAX_ATTACK_DICE = 2
EXPEDITION_AI_MIN_REGIMENTS = 20
EXPEDITION_AI_LAUNCH_DENOMINATOR = 10
# Au-dela de 300 px (le deuxieme palier de risque), les debarquements des IA
# echouaient trop souvent : elles s'interdisent les traversees plus longues.
EXPEDITION_AI_MAX_DISTANCE_PX = 300.0
# Les Cites commercantes n'embarquent pas avant ce tour : leurs expeditions
# de debut de partie etaient trop punitives pour les joueurs humains.
COMMERCIAL_CITY_EXPEDITION_FIRST_TURN = 50
RELIGION_SPREAD_INTERVAL_BY_TEMPLE_COUNT = {
    1: 30,
    2: 25,
    3: 20,
    4: 15,
    5: 10,
    6: 5,
    7: 1,
}
SCIENCE_WONDER_THRESHOLD = 100
AI_SCIENCE_WONDER_THRESHOLD = 50
CULTURE_WONDER_THRESHOLD = 50
AI_CULTURE_WONDER_THRESHOLD = 25
# Merveilles tardives : ouvertes a tous, mais seulement a partir de ce
# tour, et payantes selon la nature du batisseur.
LATE_WONDER_FIRST_TURN = 42
LATE_WONDER_COST = 500
AI_LATE_WONDER_COST = 300
TOURISM_WONDER_CULTURE = 50
TOURISM_WONDER_INCOME = 50
MERCENARY_COST = 50
FORTRESS_COST = 100
FACTORY_COST = 100
AIRPORT_COST = 100
PORT_COST = 100
CULTURAL_CENTER_COST = 200
UNIVERSITY_COST = 200
TEMPLE_COST = 300
WONDER_COST = 300
CHANGE_CAPITAL_COST = 300
# Une mission convertit un territoire quelconque a la religion nationale.
MISSION_COST = 200
CORRUPTION_COST_PER_REGIMENT = 200
REDUCED_CORRUPTION_COST_PER_REGIMENT = 40
CORRUPTION_FORTRESS_SURCHARGE = 400
CORRUPTION_INDUSTRIAL_SURCHARGE = 400
CORRUPTION_CULTURAL_CENTER_SURCHARGE = 800
CORRUPTION_BONUS_TERRITORY_SURCHARGE = 400
# Un joueur en paradis fiscal corrompt a moitie prix (regle dictee le
# 04/11/2026) : le total, surcouts compris, est divise par deux.
TAX_HAVEN_CORRUPTION_DIVISOR = 2


# ----------------------------------------------------------------------
# Version simplifiee
# ----------------------------------------------------------------------

def is_simple_mode(state) -> bool:
    """La partie est-elle en version simplifiee (uniquement le combat) ?

    ``getattr`` plutot qu'un acces direct : les regles s'appliquent aussi par
    duck typing a ``GraphicalGame`` (x45) et a d'anciennes sauvegardes, qui
    peuvent ne pas porter l'attribut.
    """
    return bool(getattr(state, "simple_mode", False))


# ----------------------------------------------------------------------
# Requetes de base sur les joueurs
# ----------------------------------------------------------------------

def is_onu_player(state: GameState, player: int) -> bool:
    return player == state.onu_player_id


def is_ai_player(state: GameState, player: int) -> bool:
    if player < 0 or is_onu_player(state, player):
        return False
    return (
        (player in state.base_ai_players or player in state.auto_controlled_players)
        and player not in state.human_controlled_players
    )


def is_human_player_id(state: GameState, player: int) -> bool:
    return 0 <= player < state.num_players and not is_ai_player(state, player)


def get_active_players(state: GameState) -> List[int]:
    return sorted({terr.owner for terr in state.territories if terr.owner >= 0})


def count_player_territories(state: GameState, player: int) -> int:
    return sum(1 for terr in state.territories if terr.owner == player)


def ensure_player_economy(state: GameState, player: int) -> None:
    if player >= 0 and player not in state.player_money:
        state.player_money[player] = 0


def assign_ai_personality_to_player(
    state: GameState, player: int, profile: Optional[str] = None, rng=random,
) -> None:
    state.ai_personalities[player] = profile if profile in AI_PROFILES else rng.choice(AI_PROFILES)
    state.ai_current_behavior.pop(player, None)


def get_ai_doctrine(state: GameState, player: int) -> str:
    """La doctrine economique d'une IA : ou passe son argent.

    Elle se lit sur le numero du joueur (cf. ``AI_DOCTRINES_ORDER``) : rien
    a tirer au sort, rien a sauvegarder, et elle ne change jamais en cours
    de partie. Un joueur repris en main par un humain garde la sienne — il
    n'en fait simplement plus rien.
    """
    if player < 0:
        return "equilibre"
    return AI_DOCTRINES_ORDER[player % len(AI_DOCTRINES_ORDER)]


def get_ai_doctrine_setting(state: GameState, player: int, key: str):
    """Un reglage de la doctrine d'une IA, avec repli sur l'equilibre."""
    doctrine = AI_DOCTRINE_SETTINGS.get(get_ai_doctrine(state, player), {})
    if key in doctrine:
        return doctrine[key]
    return AI_DOCTRINE_SETTINGS["equilibre"][key]


def get_ai_personality(state: GameState, player: int, rng=random) -> str:
    if player not in state.ai_personalities:
        assign_ai_personality_to_player(
            state, player,
            "standard" if player in state.auto_controlled_players else None,
            rng,
        )
    return state.ai_personalities.get(player, "standard")


def prepare_ai_behavior_for_turn(state: GameState, player: int, rng=random) -> None:
    """Fixe le comportement du tour : les profils "variable" retirent au sort."""
    profile = get_ai_personality(state, player, rng)
    if profile == "variable":
        state.ai_current_behavior[player] = rng.choice(["standard", "aggressive", "defensive"])
    else:
        state.ai_current_behavior[player] = profile


def set_auto_mode_for_player(state: GameState, player: int, enabled: bool, rng=random) -> None:
    """Bascule un joueur en mode IA (``enabled``) ou humain (miroir de x45).

    En mode IA le joueur recoit la personnalite "standard" ; au retour en
    mode humain, si c'est son tour, la phase revient a l'attaque (comme
    x45 : l'humain reprend son tour depuis le debut).
    """
    if player < 0 or is_onu_player(state, player):
        return
    if enabled:
        state.human_controlled_players.discard(player)
        if player not in state.base_ai_players:
            state.auto_controlled_players.add(player)
        assign_ai_personality_to_player(state, player, "standard", rng)
    else:
        state.auto_controlled_players.discard(player)
        state.human_controlled_players.add(player)
        state.ai_personalities.pop(player, None)
        state.ai_current_behavior.pop(player, None)
        if player == state.current_player and state.phase == "playing":
            state.turn_phase = "attack"


# ----------------------------------------------------------------------
# Cites commercantes
# ----------------------------------------------------------------------

def is_potential_commercial_city_player(state: GameState, player: int) -> bool:
    return player in state.commercial_city_players


def get_commercial_city_capital_id(state: GameState, player: int) -> Optional[int]:
    capital_id = state.commercial_city_capital_ids.get(player)
    if capital_id is not None:
        if 0 <= capital_id < len(state.territories) and state.territories[capital_id].owner == player:
            return capital_id
        return None
    owned = sorted(terr.id for terr in state.territories if terr.owner == player)
    if not owned:
        return None
    # Compatibilite anciennes sauvegardes : on fige (avec cache, comme x45)
    # le plus ancien territoire encore possede.
    capital_id = owned[0]
    state.commercial_city_capital_ids[player] = capital_id
    return capital_id


def is_commercial_city_player(state: GameState, player: int) -> bool:
    if player not in state.commercial_city_players:
        return False
    return get_commercial_city_capital_id(state, player) is not None


def is_commercial_city_definitively_destroyed(state: GameState, player: int) -> bool:
    if player not in state.commercial_city_players:
        return False
    capital_id = state.commercial_city_capital_ids.get(player)
    if capital_id is None or not (0 <= capital_id < len(state.territories)):
        return True
    return state.territories[capital_id].owner != player


def schedule_commercial_city_replacement_if_destroyed(state: GameState, player: int) -> Optional[str]:
    if not is_commercial_city_definitively_destroyed(state, player):
        return None
    # Les vassaux sont une mecanique abandonnee : la branche correspondante
    # de x45 est morte (aucun vassal ne peut exister) et n'est pas reprise.
    state.commercial_city_players.discard(player)
    state.commercial_city_capital_ids.pop(player, None)
    state.last_stand_bonus_players.discard(player)
    state.last_stand_bonus_territory.pop(player, None)
    assign_ai_personality_to_player(state, player, "standard")
    state.pending_commercial_city_spawns = max(0, state.pending_commercial_city_spawns) + 1
    message = (
        f"J{player + 1} perd definitivement son statut de Cite commercante. "
        "Une nouvelle Cite commercante apparaitra au debut du prochain tour."
    )
    record_major_event(state, message)
    return message


def refresh_destroyed_commercial_cities(state: GameState) -> List[str]:
    messages: List[str] = []
    for player in sorted(list(state.commercial_city_players)):
        message = schedule_commercial_city_replacement_if_destroyed(state, player)
        if message:
            messages.append(message)
    return messages


# ----------------------------------------------------------------------
# Capitales
# ----------------------------------------------------------------------

def get_regular_capital_owner(state: GameState, territory_id: int) -> Optional[int]:
    # Plusieurs joueurs peuvent pointer le meme territoire : celui qui l'a perdue
    # garde son entree (affichage "ancienne capitale") pendant qu'un autre vient
    # d'y poser sa nouvelle capitale. Le proprietaire effectif prime, sinon la
    # capitale achetee resterait inactive : ni sigle C, ni revenu x10.
    fallback: Optional[int] = None
    for player, capital_id in state.player_capital_ids.items():
        if capital_id != territory_id:
            continue
        if 0 <= territory_id < len(state.territories) and state.territories[territory_id].owner == player:
            return player
        if fallback is None:
            fallback = player
    return fallback


def is_regular_capital_territory(state: GameState, territory_id: int) -> bool:
    return get_regular_capital_owner(state, territory_id) is not None


def is_any_capital_territory(state: GameState, territory_id: int) -> bool:
    return (
        is_regular_capital_territory(state, territory_id)
        or territory_id in set(state.commercial_city_capital_ids.values())
    )


def is_active_regular_capital(state: GameState, territory_id: int) -> bool:
    original_owner = get_regular_capital_owner(state, territory_id)
    return (
        original_owner is not None
        and 0 <= territory_id < len(state.territories)
        and state.territories[territory_id].owner == original_owner
        and not is_onu_player(state, original_owner)
        and not is_potential_commercial_city_player(state, original_owner)
    )


# ----------------------------------------------------------------------
# Paradis fiscaux (dernier bastion)
# ----------------------------------------------------------------------

def get_player_tax_haven_capital_ids(state: GameState, player: int) -> Set[int]:
    if is_potential_commercial_city_player(state, player):
        if not is_commercial_city_player(state, player):
            return set()
        capital_id = get_commercial_city_capital_id(state, player)
        return {capital_id} if capital_id is not None else set()
    raw_value = state.last_stand_bonus_territory.get(player, set())
    if isinstance(raw_value, set):
        return set(raw_value)
    if isinstance(raw_value, (list, tuple)):
        return {int(tid) for tid in raw_value}
    if raw_value is None:
        return set()
    return {int(raw_value)}


def get_all_tax_haven_capital_ids(state: GameState) -> Set[int]:
    capital_ids: Set[int] = set()
    for player in (
        set(state.last_stand_bonus_players)
        | set(state.last_stand_bonus_territory)
        | set(state.commercial_city_players)
    ):
        capital_ids.update(get_player_tax_haven_capital_ids(state, player))
    return capital_ids


def is_last_stand_bonus_territory(state: GameState, territory_id: int) -> bool:
    return territory_id in get_all_tax_haven_capital_ids(state)


def is_tax_haven_player(state: GameState, player: int) -> bool:
    """Le joueur est-il en mode paradis fiscal (dernier bastion) ?

    Regle dictee : un joueur en paradis fiscal est immunise contre les
    crises et les krachs boursiers, il n'y perd jamais un ecu. Les cites
    commercantes, qui partagent la mecanique interne mais pas le statut,
    ne sont pas concernees.
    """
    if player < 0 or is_onu_player(state, player):
        return False
    if is_potential_commercial_city_player(state, player):
        return False
    return (
        player in state.last_stand_bonus_players
        and bool(get_player_tax_haven_capital_ids(state, player))
    )


def is_tax_haven_protected_player(state: GameState, player: int) -> bool:
    """Ce joueur est-il en paradis fiscal, donc intouchable hors de la guerre ?

    Regle dictee : en paradis fiscal, un joueur ne perd pas un territoire a
    cause d'une revolte, d'une trahison, ni du Trone des Ralliements. Par
    aucun moyen, en fait, sauf la conquete militaire -- une attaque ou un
    debarquement. Revolution, chaos, sedition, scission de palier, annexion
    culturelle, corruption, figement ONU, fondation de Cite commercante,
    chancellerie integratrice : rien de tout cela ne lui prend du terrain.
    Le dernier bastion est la pour qu'un joueur accule puisse se refaire :
    il faut venir le chercher les armes a la main.
    """
    return is_tax_haven_player(state, player)


def is_tax_haven_protected_territory(state: GameState, territory_id: int) -> bool:
    """Ce territoire appartient-il a un joueur en paradis fiscal ?"""
    if not (0 <= territory_id < len(state.territories)):
        return False
    return is_tax_haven_protected_player(state, state.territories[territory_id].owner)


def is_capital_immune_to_culture_annexation(state: GameState, territory_id: int) -> bool:
    """Une capitale ne s'annexe jamais par un palier culturel.

    Capitales ordinaires et capitales de cites commercantes, mais aussi la
    ville d'origine d'un joueur passe en paradis fiscal : elle reste sa
    capitale meme si elle ne figure plus dans player_capital_ids.
    """
    return (
        is_any_capital_territory(state, territory_id)
        or is_last_stand_bonus_territory(state, territory_id)
    )


def count_player_territories_fast(state: GameState, player: int) -> int:
    return sum(1 for terr in state.territories if terr.owner == player)


def is_player_last_territory(state: GameState, territory_id: int) -> bool:
    """Ce territoire est-il le dernier de son proprietaire ?

    Regle dictee : un joueur ne se fait jamais rayer de la carte par un
    evenement. Sedition, revolte, trahison, revolution, chaos, palier
    culturel, fondation de Cite commercante : aucun ne lui prend son
    dernier territoire. Seule la guerre elimine -- une attaque, un
    debarquement, une corruption. Le dernier bastion est justement la
    pour qu'un joueur acculé puisse se refaire.
    """
    if not (0 <= territory_id < len(state.territories)):
        return False
    owner = state.territories[territory_id].owner
    if owner < 0 or is_onu_player(state, owner):
        return False
    return count_player_territories_fast(state, owner) <= 1


def is_missile_immune_territory(state: GameState, territory_id: int) -> bool:
    """Un missile ne frappe jamais ce territoire.

    Sont hors d'atteinte : les capitales actives, les villes x10 des
    paradis fiscaux et des cites commercantes, et les territoires de l'ONU.
    """
    if not (0 <= territory_id < len(state.territories)):
        return False
    if is_onu_player(state, state.territories[territory_id].owner):
        return True
    return (
        is_active_regular_capital(state, territory_id)
        or is_last_stand_bonus_territory(state, territory_id)
    )


def is_territory_tax_haven_immune_to_religion(state: GameState, territory_id: int) -> bool:
    return is_last_stand_bonus_territory(state, territory_id)


def refresh_last_stand_bonus_state(state: GameState) -> None:
    """Nettoie les avantages de paradis fiscal devenus incoherents."""
    valid_ids = set(range(len(state.territories)))
    normalized_players: Set[int] = set()
    normalized_territories: dict[int, Set[int]] = {}
    for player in (
        set(state.last_stand_bonus_players)
        | set(state.last_stand_bonus_territory)
        | set(state.commercial_city_players)
    ):
        if is_potential_commercial_city_player(state, player):
            if is_commercial_city_player(state, player):
                capital_id = get_commercial_city_capital_id(state, player)
                if capital_id is not None:
                    normalized_players.add(player)
                    normalized_territories[player] = {capital_id}
            continue
        valid_capitals = {
            tid for tid in get_player_tax_haven_capital_ids(state, player)
            if tid in valid_ids and state.territories[tid].owner == player
        }
        if not valid_capitals:
            continue
        normalized_players.add(player)
        normalized_territories[player] = valid_capitals
    state.last_stand_bonus_players = normalized_players
    state.last_stand_bonus_territory = normalized_territories


def snapshot_tax_haven_turn_start_territory_counts(state: GameState) -> None:
    """Memorise les possessions PF au tout debut du tour global."""
    state.tax_haven_turn_start_territory_counts = {
        player: count_player_territories(state, player)
        for player in state.last_stand_bonus_players
    }


# ----------------------------------------------------------------------
# Evenements majeurs
# ----------------------------------------------------------------------

def queue_major_event_modal(state: GameState, title: str, events: List[str]) -> None:
    modal = sanitize_major_event_modal({"title": title, "events": events})
    if modal is None:
        return
    if state.major_event_modal is None:
        state.major_event_modal = modal
    else:
        state.major_event_modal_queue.append(modal)


def record_major_event(state: GameState, message: str) -> None:
    if not message:
        return
    clean = " ".join(str(message).split())
    if not clean:
        return
    if state.recent_major_events and state.recent_major_events[-1] == clean:
        return
    state.recent_major_events.append(clean)
    state.recent_major_events = state.recent_major_events[-8:]

    if state.phase not in ("playing", "shopping"):
        return
    human_players = [
        player for player in get_active_players(state)
        if is_human_player_id(state, player)
    ]
    collecting = getattr(state, "collecting_between_turn_events", False)
    immediate_player = (
        state.current_player
        if not collecting and state.current_player in human_players
        else None
    )
    if immediate_player is not None:
        queue_major_event_modal(state, "Evenement important", [clean])
    for player in human_players:
        if player == immediate_player:
            continue
        pending = state.pending_major_events_for_humans.setdefault(player, [])
        if not pending or pending[-1] != clean:
            pending.append(clean)
            state.pending_major_events_for_humans[player] = pending[-20:]


# ----------------------------------------------------------------------
# Replay
# ----------------------------------------------------------------------

def build_replay_snapshot(state: GameState, label: str = "") -> dict:
    return {
        "turn": int(state.turn),
        "player": int(state.current_player),
        "label": str(label),
        "owners": [int(territory.owner) for territory in state.territories],
        "regiments": [int(territory.regiments) for territory in state.territories],
        "reinforcement_bonuses": [int(territory.reinforcement_bonus) for territory in state.territories],
        "precious_mines": sorted(int(tid) for tid in state.precious_mineral_mine_ids),
        "wonders": {str(kind): int(tid) for kind, tid in state.wonder_territories.items()},
        "fortresses": sorted(int(tid) for tid in state.fortress_territory_ids),
        "factories": sorted(int(tid) for tid in state.factory_territory_ids),
        "airports": sorted(int(tid) for tid in state.airport_territory_ids),
        "ports": sorted(int(tid) for tid in state.port_territory_ids),
        "cultural_centers": sorted(int(tid) for tid in state.cultural_center_ages),
        "ruins": sorted(int(tid) for tid in state.ruin_territory_ids),
        "universities": sorted(int(tid) for tid in state.university_territory_ids),
        "temples": sorted(int(tid) for tid in state.temple_territory_ids),
        "sanctuaries": sorted(int(tid) for tid in state.sanctuary_territory_ids),
        "submitted": sorted(int(tid) for tid in state.submitted_territory_ids),
        "capitals": {str(player): int(tid) for player, tid in state.player_capital_ids.items()},
        "commercial_capitals": {str(player): int(tid) for player, tid in state.commercial_city_capital_ids.items()},
        "commercial_players": sorted(int(player) for player in state.commercial_city_players),
        "nation_players": sorted(int(player) for player in state.nation_players),
        "religious_influence": {str(tid): int(religion_id) for tid, religion_id in state.religious_influence.items()},
        "religion_holy_sites": {str(religion_id): int(tid) for religion_id, tid in state.religion_holy_sites.items()},
        "religion_foundation_turns": {str(religion_id): int(turn) for religion_id, turn in state.religion_foundation_turns.items()},
        "religion_last_spread_turns": {str(religion_id): int(turn) for religion_id, turn in state.religion_last_spread_turns.items()},
        "money": {str(player): int(value) for player, value in state.player_money.items()},
        "science": {str(player): int(value) for player, value in state.player_science.items()},
        "bridges": [
            {
                "a": int(a),
                "b": int(b),
                "start": list(state.bridge_link_points[(a, b)][0]),
                "end": list(state.bridge_link_points[(a, b)][1]),
                "fragile": (a, b) in state.fragile_bridge_links,
            }
            for a, b in sorted(state.bridge_links)
            if (a, b) in state.bridge_link_points
        ],
    }


def replay_snapshot_signature(snapshot: dict) -> tuple:
    return (
        tuple(snapshot.get("owners", [])),
        tuple(snapshot.get("regiments", [])),
        tuple(snapshot.get("reinforcement_bonuses", [])),
        tuple(snapshot.get("precious_mines", [])),
        tuple(sorted(snapshot.get("wonders", {}).items())),
        tuple(snapshot.get("fortresses", [])),
        tuple(snapshot.get("factories", [])),
        tuple(snapshot.get("airports", [])),
        tuple(snapshot.get("ports", [])),
        tuple(snapshot.get("cultural_centers", [])),
        tuple(snapshot.get("ruins", [])),
        tuple(snapshot.get("universities", [])),
        tuple(snapshot.get("temples", [])),
        tuple(snapshot.get("sanctuaries", [])),
        tuple(sorted(snapshot.get("religious_influence", {}).items())),
        tuple(
            (
                item.get("a"), item.get("b"), tuple(item.get("start", [])),
                tuple(item.get("end", [])), bool(item.get("fragile", False))
            )
            for item in snapshot.get("bridges", [])
        ),
    )


def record_replay_snapshot(state: GameState, label: str = "", force: bool = False) -> None:
    if not state.territories:
        return
    snapshot = build_replay_snapshot(state, label)
    if state.replay_history and not force:
        previous = state.replay_history[-1]
        if replay_snapshot_signature(previous) == replay_snapshot_signature(snapshot):
            if label:
                previous["label"] = label
                previous["turn"] = int(state.turn)
                previous["player"] = int(state.current_player)
            return
    state.replay_history.append(snapshot)
    if len(state.replay_history) > MAX_REPLAY_SNAPSHOTS:
        first = state.replay_history[0]
        state.replay_history = [first] + state.replay_history[-(MAX_REPLAY_SNAPSHOTS - 1):]


# ----------------------------------------------------------------------
# Sanitisations
# ----------------------------------------------------------------------

def sanitize_player_capitals(state: GameState) -> None:
    valid_ids = set(range(len(state.territories)))
    state.player_capital_ids = {
        int(player): int(tid)
        for player, tid in state.player_capital_ids.items()
        if int(player) >= 0
        and int(player) < state.num_players
        and int(player) not in state.commercial_city_players
        and int(tid) in valid_ids
    }
    state.sanctuary_territory_ids.difference_update(set(state.player_capital_ids.values()))


def sanitize_vassal_territories(state: GameState) -> None:
    # Mecanique abandonnee : x45 vide les structures de vassalite ; GameState
    # ne les stocke plus du tout (emises vides a la serialisation).
    return


def sanitize_submitted_territories(state: GameState) -> None:
    valid_ids = set(range(len(state.territories)))
    state.submitted_territory_ids = {
        tid for tid in state.submitted_territory_ids
        if tid in valid_ids and state.territories[tid].owner == state.onu_player_id
    }
    state.submitted_territory_overlords = {
        tid: int(overlord)
        for tid, overlord in state.submitted_territory_overlords.items()
        if tid in state.submitted_territory_ids and 0 <= int(overlord) < state.num_players
    }
    state.submitted_territory_created_turns = {
        tid: max(1, int(state.submitted_territory_created_turns.get(tid, state.turn)))
        for tid in state.submitted_territory_ids
        if tid in state.submitted_territory_overlords
    }
    state.integrated_submitted_territories = {
        int(player): {
            int(tid) for tid in territory_ids
            if 0 <= int(tid) < len(state.territories) and state.territories[int(tid)].owner == int(player)
        }
        for player, territory_ids in state.integrated_submitted_territories.items()
        if 0 <= int(player) < state.num_players
    }
    state.sanctuary_territory_ids.update(state.submitted_territory_ids)


def sanitize_religion_state(state: GameState) -> None:
    valid_ids = set(range(len(state.territories)))
    valid_religions = set(range(len(RELIGIONS)))
    state.religion_founders = {
        int(player): int(religion_id)
        for player, religion_id in state.religion_founders.items()
        if 0 <= int(player) < state.num_players and int(religion_id) in valid_religions
    }
    used_religions = set(state.religion_founders.values())
    used_religions.update(get_founded_wonder_religion_ids(state))
    state.religion_foundation_turns = {
        int(religion_id): max(1, int(turn))
        for religion_id, turn in state.religion_foundation_turns.items()
        if int(religion_id) in used_religions
    }
    state.religion_last_spread_turns = {
        religion_id: max(
            state.religion_foundation_turns.get(religion_id, 1),
            int(state.religion_last_spread_turns.get(
                religion_id,
                state.religion_foundation_turns.get(religion_id, state.turn),
            )),
        )
        for religion_id in used_religions
    }
    state.religion_holy_sites = {
        int(religion_id): int(tid)
        for religion_id, tid in state.religion_holy_sites.items()
        if int(religion_id) in used_religions and int(tid) in valid_ids
    }
    state.religious_influence = {
        int(tid): int(religion_id)
        for tid, religion_id in state.religious_influence.items()
        if int(tid) in valid_ids
        and int(religion_id) in used_religions
        and not is_territory_tax_haven_immune_to_religion(state, int(tid))
    }


def enforce_commercial_city_wonder_exclusivity(state: GameState) -> None:
    if "golden_pact_palace" not in state.wonder_territories:
        return
    commercial_players = set(state.commercial_city_players)
    state.active_alliances = {
        key: expires_turn
        for key, expires_turn in state.active_alliances.items()
        if key[0] not in commercial_players and key[1] not in commercial_players
    }
    state.alliance_start_turns = {
        key: start_turn for key, start_turn in state.alliance_start_turns.items()
        if key in state.active_alliances
    }
    state.active_offensive_alliances = {
        key: data
        for key, data in state.active_offensive_alliances.items()
        if key[0] not in commercial_players and key[1] not in commercial_players and data[0] not in commercial_players
    }
    state.offensive_alliance_start_turns = {
        key: start_turn for key, start_turn in state.offensive_alliance_start_turns.items()
        if key in state.active_offensive_alliances
    }
    state.active_ai_alliances = {
        key: expires_turn
        for key, expires_turn in state.active_ai_alliances.items()
        if not (set(key) & commercial_players)
    }
    state.ai_alliance_start_turns = {
        key: start_turn for key, start_turn in state.ai_alliance_start_turns.items()
        if key in state.active_ai_alliances
    }


def enforce_golden_territory_onu_immunity(state: GameState, rng=random) -> None:
    if not state.golden_territory_ids:
        return
    golden_ids = {tid for tid in state.golden_territory_ids if 0 <= tid < len(state.territories)}
    if not golden_ids:
        return
    state.sanctuary_territory_ids.difference_update(golden_ids)
    active_players = [
        player for player in range(state.num_players)
        if player >= 0 and not is_onu_player(state, player)
    ]
    for territory_id in golden_ids:
        terr = state.territories[territory_id]
        if terr.owner == state.onu_player_id or terr.owner < 0:
            terr.owner = rng.choice(active_players) if active_players else 0
            terr.regiments = max(1, terr.regiments)


def sync_late_resource_lifetimes(state: GameState) -> None:
    """Recale les compteurs de duree de vie des ressources tardives.

    Une ressource presente sans tour d'apparition connu — sauvegarde
    anterieure a la regle des vingt tours, ou gisement pose par une autre
    mecanique — repart pour un cycle complet depuis le tour courant. Les
    compteurs orphelins (ressource disparue entre-temps, par exemple un
    territoire passe a l'ONU) sont oublies.

    Appele au changement de tour global, pas au chargement : la sauvegarde
    relue reste ainsi identique a l'octet pres.
    """
    ensure_permanent_wonder_reinforcement_bonuses(state)
    bonus_5_ids = {
        terr.id for terr in state.territories
        if terr.reinforcement_bonus == 5
        and not is_permanent_bonus_5_wonder_territory(state, terr.id)
    }
    # Le filtre ci-dessous jette aussi le compteur qu'une partie commencee
    # avant ce correctif avait attribue au territoire du Sceau : son +5
    # cessait alors au bout de vingt tours, sans rien pour le remplacer.
    state.bonus_5_spawn_turns = {
        tid: int(turn) for tid, turn in state.bonus_5_spawn_turns.items()
        if tid in bonus_5_ids
    }
    for territory_id in sorted(bonus_5_ids - set(state.bonus_5_spawn_turns)):
        state.bonus_5_spawn_turns[territory_id] = state.turn

    state.precious_mineral_mine_spawn_turns = {
        tid: int(turn) for tid, turn in state.precious_mineral_mine_spawn_turns.items()
        if tid in state.precious_mineral_mine_ids
    }
    for territory_id in sorted(
        set(state.precious_mineral_mine_ids) - set(state.precious_mineral_mine_spawn_turns)
    ):
        state.precious_mineral_mine_spawn_turns[territory_id] = state.turn


def sanitize_economy_state(state: GameState) -> None:
    valid_ids = set(range(len(state.territories)))
    sanitize_player_capitals(state)
    sanitize_submitted_territories(state)
    sanitize_vassal_territories(state)
    state.fortress_territory_ids = {tid for tid in state.fortress_territory_ids if tid in valid_ids}
    state.precious_mineral_mine_ids = {
        tid for tid in state.precious_mineral_mine_ids if tid in valid_ids
    }
    sanitized_wonders: dict[str, int] = {}
    occupied_wonder_territories: Set[int] = set()
    for wonder_type, territory_id in state.wonder_territories.items():
        if wonder_type not in WONDER_DEFINITIONS:
            continue
        territory_id = int(territory_id)
        if territory_id not in valid_ids or territory_id in occupied_wonder_territories:
            continue
        sanitized_wonders[wonder_type] = territory_id
        occupied_wonder_territories.add(territory_id)
    state.wonder_territories = sanitized_wonders
    # Chantiers de l'Apocalypse : on jette ceux dont le territoire n'existe
    # plus, ceux sans proprietaire connu, et tous si le sceau est deja ferme.
    state.apocalypse_site_stages = {
        tid: max(0, int(stages))
        for tid, stages in state.apocalypse_site_stages.items()
        if tid in valid_ids and 0 < int(stages) < APOCALYPSE_STAGES
        and tid in state.apocalypse_site_owners
        and "apocalypse_seal" not in sanitized_wonders
    }
    state.apocalypse_site_owners = {
        tid: int(owner) for tid, owner in state.apocalypse_site_owners.items()
        if tid in state.apocalypse_site_stages
    }
    raw_factory_ids = {tid for tid in state.factory_territory_ids if tid in valid_ids}
    raw_airport_ids = {tid for tid in state.airport_territory_ids if tid in valid_ids}
    raw_port_ids = {tid for tid in state.port_territory_ids if tid in valid_ids}

    # Regle generale : un seul amenagement industriel par territoire.
    state.factory_territory_ids = set(raw_factory_ids)
    state.airport_territory_ids = {
        tid for tid in raw_airport_ids
        if tid not in state.factory_territory_ids
    }
    state.port_territory_ids = {
        tid for tid in raw_port_ids
        if tid not in state.factory_territory_ids and tid not in state.airport_territory_ids
    }
    # Les alias herites industry_* de x45 sont derives a la serialisation
    # (etat.to_payload) et ne sont pas stockes dans GameState.
    state.fortress_capture_counts = {
        tid: max(0, int(state.fortress_capture_counts.get(tid, 0)))
        for tid in state.fortress_territory_ids
    }
    state.industrial_capture_counts = {
        tid: max(0, int(state.industrial_capture_counts.get(tid, 0)))
        for tid in (state.factory_territory_ids | state.airport_territory_ids | state.port_territory_ids)
    }
    state.cultural_center_ages = {
        tid: [max(0, int(age)) for age in ages[:MAX_CULTURAL_CENTERS_PER_TERRITORY]]
        for tid, ages in state.cultural_center_ages.items()
        if tid in valid_ids and ages
    }
    state.cultural_capture_counts = {
        tid: max(0, int(state.cultural_capture_counts.get(tid, 0)))
        for tid in state.cultural_center_ages
    }
    state.ruin_territory_ids = {
        int(tid) for tid in state.ruin_territory_ids if int(tid) in valid_ids
    }
    state.university_territory_ids = {
        tid for tid in state.university_territory_ids
        if tid in valid_ids
    }
    state.university_capture_counts = {
        tid: max(0, int(state.university_capture_counts.get(tid, 0)))
        for tid in state.university_territory_ids
    }
    state.university_ages = {
        tid: max(0, int(state.university_ages.get(tid, 0)))
        for tid in state.university_territory_ids
    }
    state.temple_territory_ids = {
        tid for tid in state.temple_territory_ids
        if tid in valid_ids
    }
    state.temple_capture_counts = {
        tid: max(0, int(state.temple_capture_counts.get(tid, 0)))
        for tid in state.temple_territory_ids
    }
    sanitize_religion_state(state)
    state.player_science = {
        int(player): max(0, int(points))
        for player, points in state.player_science.items()
        if 0 <= int(player) < state.num_players
    }
    state.culture_expansion_milestones = {
        int(player): max(0, int(milestone) // 50 * 50)
        for player, milestone in state.culture_expansion_milestones.items()
        if 0 <= int(player) < state.num_players
    }
    state.commercial_city_capital_ids = {
        int(player): int(tid)
        for player, tid in state.commercial_city_capital_ids.items()
        if int(player) in state.commercial_city_players
        and int(tid) in valid_ids
    }
    refresh_destroyed_commercial_cities(state)
    ally = getattr(state, "eternal_ally_player", None)
    if ally is not None and not (0 <= ally < state.num_players):
        state.eternal_ally_player = None
        state.eternal_ally_patron = None
    refresh_last_stand_bonus_state(state)
    enforce_commercial_city_wonder_exclusivity(state)
    for player in range(state.num_players):
        ensure_player_economy(state, player)


def sanitize_after_load(state: GameState, rng=random, phase_before_load: str = "setup") -> None:
    """Applique les sanitisations de x45 apres un chargement de sauvegarde.

    Miroir exact de la fin de ``apply_saved_game_state`` (x45 : 1506-1518),
    a appeler juste apres ``GameState.from_payload``. Comme dans x45 :
    - le statut paradis fiscal charge est mis de cote pendant
      ``sanitize_economy_state`` (qui verrait sinon des incoherences), puis
      restaure et re-normalise ;
    - ``phase_before_load`` reproduit la phase de x45 pendant le chargement
      ("setup"/"start_menu" : les evenements majeurs ne creent pas de modale).
    """
    saved_last_stand_bonus_players = {int(player) for player in state.last_stand_bonus_players}
    saved_last_stand_bonus_territory = {
        int(player): {int(tid) for tid in capital_ids}
        for player, capital_ids in state.last_stand_bonus_territory.items()
    }
    state.last_stand_bonus_players = set()
    state.last_stand_bonus_territory = {}
    state.phase = phase_before_load

    sanitize_economy_state(state)
    sanitize_player_capitals(state)
    enforce_golden_territory_onu_immunity(state, rng)

    state.last_stand_bonus_players = saved_last_stand_bonus_players
    state.last_stand_bonus_territory = saved_last_stand_bonus_territory
    refresh_last_stand_bonus_state(state)
    sanitize_religion_state(state)
    sanitize_special_territories(state)
    if not state.tax_haven_turn_start_territory_counts:
        snapshot_tax_haven_turn_start_territory_counts(state)
    state.phase = "playing"
    if not state.replay_history:
        record_replay_snapshot(state, f"Reprise de la partie au tour {state.turn}", force=True)
    # Miroir du reset_ai_turn_state de fin de chargement : si le joueur
    # courant est une IA, son comportement du tour est fixe (les profils
    # "variable" retirent au sort).
    if is_ai_player(state, state.current_player):
        prepare_ai_behavior_for_turn(state, state.current_player, rng)


# ----------------------------------------------------------------------
# Structures industrielles, merveilles, religion (requetes)
# ----------------------------------------------------------------------

def get_industrial_structure_count(state: GameState, territory_id: int) -> int:
    return sum(
        1 for ids in (state.factory_territory_ids, state.airport_territory_ids, state.port_territory_ids)
        if territory_id in ids
    )


def player_has_complete_industrial_set(state: GameState, player: int) -> bool:
    if player < 0 or is_onu_player(state, player):
        return False
    owned_ids = {terr.id for terr in state.territories if terr.owner == player}
    return (
        bool(state.factory_territory_ids & owned_ids)
        and bool(state.airport_territory_ids & owned_ids)
        and bool(state.port_territory_ids & owned_ids)
    )


def get_wonder_controller(state: GameState, wonder_type: str) -> Optional[int]:
    territory_id = state.wonder_territories.get(wonder_type)
    if territory_id is None or not (0 <= territory_id < len(state.territories)):
        return None
    owner = state.territories[territory_id].owner
    if owner < 0 or is_onu_player(state, owner):
        return None
    return owner


def player_controls_wonder(state: GameState, player: int, wonder_type: str) -> bool:
    return get_wonder_controller(state, wonder_type) == player


def is_territory_protected_from_ai_attacks(state: GameState, territory_id: int) -> bool:
    """Le Rempart d'Ivoire protege son territoire des attaques des IA."""
    return state.wonder_territories.get("ivory_rampart") == territory_id


def get_ai_wonder_controller(state: GameState, wonder_type: str) -> Optional[int]:
    """Le controleur d'une merveille des IA, s'il en est bien une.

    Les trois merveilles des IA se batissent comme les autres, mais elles
    ne rendent rien a un humain : entre ses mains elles sont mortes, et
    c'est la seule raison qu'il a d'en prendre une — la refuser aux IA.
    """
    controller = get_wonder_controller(state, wonder_type)
    if controller is None or not is_ai_player(state, controller):
        return None
    return controller


def is_territory_protected_from_human_attacks(state: GameState, territory_id: int) -> bool:
    """Le Rempart d'Obsidienne protege son territoire des attaques humaines.

    Miroir exact du Rempart d'Ivoire, du cote des IA — et comme lui, il
    n'arrete que les attaques : ni missile, ni corruption, ni revolte.
    """
    if state.wonder_territories.get("obsidian_rampart") != territory_id:
        return False
    return get_ai_wonder_controller(state, "obsidian_rampart") is not None


def is_player_immune_to_market_events(state: GameState, player: int) -> bool:
    """La Banque de Threl met son controleur IA a l'abri des krachs."""
    return get_ai_wonder_controller(state, "threl_bank") == player


def get_ai_integration_wonder_controller(
    state: GameState, wonder_type: str,
) -> Optional[int]:
    """Le controleur IA dont cette chancellerie joue vraiment.

    Les deux ne se cumulent pas : qui tient la Chancellerie de Vorlan ne
    tire rien du Conclave de Thyr, meme s'il l'a pris aussi. La premiere
    annule la seconde — ni le tirage, ni l'immunite aux revoltes.
    """
    controller = get_ai_wonder_controller(state, wonder_type)
    if controller is None:
        return None
    if (
        wonder_type == SECOND_CHANCELLERY_WONDER
        and get_ai_wonder_controller(state, FIRST_CHANCELLERY_WONDER) == controller
    ):
        return None
    return controller


def is_player_immune_to_revolt_by_wonder(state: GameState, player: int) -> bool:
    """Le Conclave de Thyr : ni revolte, ni revolution, ni trahison.

    L'immunite suit la merveille : elle passe a qui prend son territoire,
    et elle s'eteint si son controleur tient aussi la Chancellerie de
    Vorlan (pas de cumul) ou s'il n'est pas une IA.
    """
    return get_ai_integration_wonder_controller(state, SECOND_CHANCELLERY_WONDER) == player


def get_player_temple_count(state: GameState, player: int) -> int:
    if player < 0 or is_onu_player(state, player):
        return 0
    return sum(
        1
        for territory_id in state.temple_territory_ids
        if 0 <= territory_id < len(state.territories)
        and state.territories[territory_id].owner == player
    )


def get_national_religion_influenced_territory_count(state: GameState, player: int) -> int:
    religion_ids: Set[int] = set()
    founded_religion_id = state.religion_founders.get(player)
    if founded_religion_id is not None:
        religion_ids.add(founded_religion_id)
    for religion_id, wonder_type in WONDER_RELIGION_SOURCES.items():
        if player_controls_wonder(state, player, wonder_type):
            religion_ids.add(religion_id)
    if not religion_ids:
        return 0
    return sum(
        1
        for territory in state.territories
        if territory.owner == player
        and state.religious_influence.get(territory.id) in religion_ids
    )


def get_player_national_religion_id(state: GameState, player: int) -> Optional[int]:
    """La religion nationale fondee par ce joueur, s'il en a une.

    La religion de la merveille (Elyrion) n'est jamais une religion nationale :
    elle n'ouvre ni l'immunite aux revoltes, ni les missions, ni la victoire
    religieuse.
    """
    if player < 0:
        return None
    religion_id = state.religion_founders.get(player)
    if religion_id is None or is_wonder_religion(religion_id):
        return None
    return religion_id


def get_religion_influence_count(state: GameState, religion_id: int) -> int:
    """Le nombre de territoires de la carte sous l'influence de cette religion.

    Peu importe qui les possede : c'est l'extension de la foi qui compte.
    """
    territory_count = len(state.territories)
    return sum(
        1 for tid, rid in state.religious_influence.items()
        if rid == religion_id and 0 <= tid < territory_count
    )


def get_religious_income_bonus(state: GameState, player: int) -> int:
    influenced_count = get_national_religion_influenced_territory_count(state, player)
    return influenced_count * RELIGIOUS_INCOME_BONUS_PER_TERRITORY


def get_religious_reinforcement_bonus(state: GameState, player: int) -> int:
    influenced_count = get_national_religion_influenced_territory_count(state, player)
    if influenced_count <= 0:
        return 0
    return math.ceil(influenced_count / RELIGIOUS_REINFORCEMENT_TERRITORIES_PER_BONUS)


def get_controlled_holy_site_count(state: GameState, player: int) -> int:
    return sum(
        1
        for tid in state.religion_holy_sites.values()
        if 0 <= tid < len(state.territories) and state.territories[tid].owner == player
    )


def get_required_holy_site_count_for_victory(state: GameState) -> int:
    """Les cinq lieux sacres nationaux, plus ceux des religions conquerantes."""
    return WONDER_RELIGION_ID + len(get_founded_wonder_religion_ids(state))


def get_player_victory_religion_ids(state: GameState, player: int) -> List[int]:
    """Les fois qui peuvent porter la victoire religieuse d'un joueur.

    Sa religion nationale, et toute religion conquerante — Elyrion, Solmyre —
    dont il tient la merveille fondatrice. Une religion de merveille n'est
    toujours pas une religion nationale (ni immunite aux revoltes, ni
    missions), mais son extension compte desormais pour qui la controle :
    sans cela, celui qui la repand sur la carte s'interdisait a lui-meme
    l'objectif religieux.
    """
    if player < 0:
        return []
    religions: List[int] = []
    national = get_player_national_religion_id(state, player)
    if national is not None:
        religions.append(national)
    for religion_id in get_founded_wonder_religion_ids(state):
        if get_religion_founder(state, religion_id) == player:
            religions.append(religion_id)
    return religions


def get_victory_religion_influence(
    state: GameState, players,
) -> Optional[Tuple[int, int, int]]:
    """L'etendue de la foi d'un bloc : ``(religion, porteur, influence)``.

    L'influence s'additionne sur toutes les fois du bloc — religions
    nationales et religions conquerantes dont il tient la merveille. Un
    territoire n'est jamais sous deux religions a la fois, donc rien n'est
    compte deux fois ; et celui dont la foi conquerante recouvre sa propre
    religion nationale ne perd plus ce qu'elle lui prend.

    La religion nommee est la mieux etendue des siennes : c'est elle qu'on
    cite dans l'annonce du palier.
    """
    total = 0
    meilleur: Optional[Tuple[int, int, int]] = None
    for member in players:
        for religion_id in get_player_victory_religion_ids(state, member):
            influence = get_religion_influence_count(state, religion_id)
            total += influence
            if meilleur is None or influence > meilleur[2]:
                meilleur = (religion_id, member, influence)
    if meilleur is None:
        return None
    return (meilleur[0], meilleur[1], total)


def get_required_influence_count_for_religion_victory(state: GameState, player: int) -> int:
    """Combien de territoires sous influence pour franchir le palier religieux.

    Les trois quarts de la carte, pour tout le monde.
    """
    total = len(state.territories)
    if total <= 0:
        return 0
    ratio = (
        AI_NATIONAL_RELIGION_VICTORY_RATIO if is_ai_player(state, player)
        else NATIONAL_RELIGION_VICTORY_RATIO
    )
    return math.ceil(total * ratio)


def is_holy_site_victory_active(state: GameState) -> bool:
    required = get_required_holy_site_count_for_victory(state)
    return len(state.religion_holy_sites) >= required


# ----------------------------------------------------------------------
# Revenus
# ----------------------------------------------------------------------

def is_colonized_player(state: GameState, player: int) -> bool:
    # Mecanique abandonnee, comme dans x45.
    return False


def calculate_territory_income(state: GameState, territory: Territory) -> int:
    if territory.owner == state.onu_player_id:
        return 0
    base_income = max(1, len(territory.neighbors))
    industrial_count = get_industrial_structure_count(state, territory.id)
    income = base_income + (base_income * industrial_count)
    is_tax_haven_capital = territory.id in get_player_tax_haven_capital_ids(state, territory.owner)
    is_regular_capital = is_active_regular_capital(state, territory.id)
    if is_tax_haven_capital or is_regular_capital:
        income *= CAPITAL_INCOME_MULTIPLIER
    if state.wonder_territories.get("croesus_fountain") == territory.id:
        # Fontaine de Cresus : l'argent du territoire est quintuple, en
        # plus des autres multiplicateurs eventuels.
        income *= 5
    return income


def calculate_submitted_territory_income(state: GameState, territory: Territory) -> int:
    base_income = max(1, len(territory.neighbors))
    industrial_count = get_industrial_structure_count(state, territory.id)
    income = base_income + (base_income * industrial_count)
    if state.wonder_territories.get("croesus_fountain") == territory.id:
        income *= 5
    return income


def calculate_submitted_territory_tribute(state: GameState, player: int) -> int:
    if player < 0 or is_onu_player(state, player):
        return 0
    sanitize_submitted_territories(state)
    return sum(
        calculate_submitted_territory_income(state, state.territories[tid])
        for tid, overlord in state.submitted_territory_overlords.items()
        if overlord == player and 0 <= tid < len(state.territories)
    )


def is_tax_haven_income_bonus_active(state: GameState, player: int) -> bool:
    return (
        player in state.last_stand_bonus_players
        and bool(get_player_tax_haven_capital_ids(state, player))
        and player_has_complete_industrial_set(state, player)
    )


def calculate_player_income(state: GameState, player: int) -> int:
    if is_onu_player(state, player):
        return 0
    income = sum(
        calculate_territory_income(state, terr)
        for terr in state.territories if terr.owner == player
    )
    income += calculate_submitted_territory_tribute(state, player)
    if is_tax_haven_income_bonus_active(state, player):
        income = (income * 3) // 2
    if player in state.nation_players:
        income //= NATION_INCOME_DIVISOR
    income += get_religious_income_bonus(state, player)
    owned_mines = sum(
        1 for tid in state.precious_mineral_mine_ids
        if 0 <= tid < len(state.territories) and state.territories[tid].owner == player
    )
    income += owned_mines * PRECIOUS_MINERAL_MINE_INCOME
    # Les ruines rendent un montant fixe, comme les mines : ni multiplie par
    # la capitale, ni divise par le statut de nation.
    income += get_player_ruin_count(state, player) * RUIN_INCOME
    if player_controls_wonder(state, player, "kaleth_gardens"):
        income += TOURISM_WONDER_INCOME
    if is_apocalypse_active(state):
        # L'age de tenebres : tout est divise, sauf ce que le sceau rend a
        # son propre territoire.
        income //= APOCALYPSE_DIVISOR
        income += get_apocalypse_income_bonus(state, player)
        income += get_post_apocalypse_mine_income(state, player)
    # La Veine inepuisable echappe a tout, y compris a l'age de tenebres.
    income += get_endless_vein_income(state, player)
    return income


def collect_income_for_player(state: GameState, player: int) -> int:
    if player < 0 or is_onu_player(state, player):
        return 0
    ensure_player_economy(state, player)
    income = calculate_player_income(state, player)
    state.player_money[player] += income
    return income


# ----------------------------------------------------------------------
# Renforts de fin de tour
# ----------------------------------------------------------------------

@dataclass
class ReinforcementReport:
    """Resultat de ``grant_reinforcements`` : etat + message a afficher.

    ``kind`` permet a l'appelant (x45 ou le futur serveur) de choisir la
    presentation : "colonisation" (aucun renfort), "plafond" (limite de
    regiments atteinte) ou "renforts" (renforts distribues).
    """

    kind: str
    message: str


def player_controls_bonus_5(state: GameState, player: int) -> bool:
    return any(
        terr.owner == player and terr.reinforcement_bonus == 5
        for terr in state.territories
    )


def get_reinforcement_regiment_limit(state: GameState, player: int) -> int:
    if player_controls_bonus_5(state, player):
        return MAX_REINFORCEMENT_ELIGIBLE_REGIMENTS_WITH_BONUS_5
    return MAX_REINFORCEMENT_ELIGIBLE_REGIMENTS


def get_ai_reinforcement_bonus(state: GameState, player: int) -> int:
    if not is_ai_player(state, player):
        return 0
    bonus = 0
    for start_turn, stage_bonus in AI_REINFORCEMENT_BONUS_STAGES:
        if state.turn < start_turn:
            break
        bonus = stage_bonus
    return bonus


def is_player_own_capital(state: GameState, territory_id: int, player: int) -> bool:
    """Le territoire est-il la capitale en titre de ce joueur, qu'il tient ?"""
    if territory_id == get_active_regular_capital_id_for_player(state, player):
        return True
    return (
        is_commercial_city_player(state, player)
        and territory_id == get_commercial_city_capital_id(state, player)
    )


def place_end_turn_reinforcement(state: GameState, terr: Territory, player: int) -> bool:
    """Place un renfort, ou le convertit en ecus si le territoire a une universite.

    Exceptions : un joueur reduit a son dernier territoire touche ses renforts
    en regiments meme sous une universite — elle ne doit pas le condamner en
    asphyxiant sa seule source de troupes. Et la capitale du joueur (ordinaire
    ou marchande) garde toujours ses renforts militaires, universite ou non.
    Regle dictee le 12/12/2026 : la ville en paradis fiscal aussi, meme
    quand elle n'est pas la capitale.
    """
    exempt = (
        is_player_own_capital(state, terr.id, player)
        or terr.id in get_player_tax_haven_capital_ids(state, player)
    )
    if terr.id in state.university_territory_ids and not exempt:
        owned_count = sum(1 for t in state.territories if t.owner == player)
        if owned_count > 1:
            ensure_player_economy(state, player)
            state.player_money[player] += 10
            return True
    terr.regiments += 1
    return False


def place_minimum_reinforcements(state: GameState, owned: List[Territory], rng=random) -> int:
    """Pose le minimum garanti de regiments, sans conversion par universite."""
    for _ in range(MIN_REINFORCEMENT_REGIMENTS_PER_TURN):
        rng.choice(owned).regiments += 1
    return MIN_REINFORCEMENT_REGIMENTS_PER_TURN


def grant_reinforcements(state: GameState, player: int, rng=random) -> Optional[ReinforcementReport]:
    if is_onu_player(state, player):
        return None
    owned = [t for t in state.territories if t.owner == player]
    if not owned:
        return None
    if is_colonized_player(state, player):
        minimum = place_minimum_reinforcements(state, owned, rng)
        return ReinforcementReport(
            "colonisation",
            f"Joueur {player + 1}: colonisation en cours, seulement {minimum} renfort(s) minimum garanti(s).",
        )
    total_regiments = sum(max(0, terr.regiments) for terr in owned)
    regiment_limit = get_reinforcement_regiment_limit(state, player)
    if total_regiments >= regiment_limit:
        minimum = place_minimum_reinforcements(state, owned, rng)
        # Sans boutique, il n'y a plus de mercenaires a proposer en secours.
        recours = "" if is_simple_mode(state) else " Mercenaires toujours achetables."
        return ReinforcementReport(
            "plafond",
            f"Joueur {player + 1}: plafond atteint ({total_regiments} regiment(s), "
            f"plafond {regiment_limit}), {minimum} renfort(s) minimum garanti(s).{recours}",
        )
    controlled_territories = len(owned)
    ultra_owned = sum(1 for t in owned if t.reinforcement_bonus == 3)
    bonus_5_owned = sum(1 for t in owned if t.reinforcement_bonus == 5)
    base_reinforcements = min(MAX_REINFORCEMENTS_PER_TURN, math.ceil(controlled_territories / 3))
    bonus_reinforcements = ultra_owned * 3
    bonus_5_reinforcements = bonus_5_owned * 5
    religious_influenced_territories = get_national_religion_influenced_territory_count(state, player)
    religious_reinforcements = get_religious_reinforcement_bonus(state, player)
    ai_reinforcements = get_ai_reinforcement_bonus(state, player)
    reinforcements = (
        base_reinforcements + bonus_reinforcements + bonus_5_reinforcements
        + religious_reinforcements + ai_reinforcements
    )
    fortress_owned = [t for t in owned if t.id in state.fortress_territory_ids]
    fortress_reinforcements = 0
    university_conversions = 0

    if fortress_owned:
        priority_count = min(3, reinforcements)
        for _ in range(priority_count):
            terr = rng.choice(fortress_owned)
            if place_end_turn_reinforcement(state, terr, player):
                university_conversions += 1
            fortress_reinforcements += 1

        for _ in range(reinforcements - priority_count):
            terr = rng.choice(owned)
            if place_end_turn_reinforcement(state, terr, player):
                university_conversions += 1
    else:
        for _ in range(reinforcements):
            terr = rng.choice(owned)
            if place_end_turn_reinforcement(state, terr, player):
                university_conversions += 1

    bonus_text = f", bonus +3: {bonus_reinforcements}" if bonus_reinforcements else ""
    bonus_5_text = f", bonus +5: {bonus_5_reinforcements}" if bonus_5_reinforcements else ""
    ai_bonus_text = f", progression IA: {ai_reinforcements}" if ai_reinforcements else ""
    religion_text = (
        f", bonus religieux: {religious_reinforcements} pour "
        f"{religious_influenced_territories} territoire(s) sous influence nationale"
        if religious_reinforcements else ""
    )
    fortress_text = f", dont {fortress_reinforcements} prioritaire(s) en forteresse" if fortress_reinforcements else ""
    university_text = f", {university_conversions} converti(s) en {university_conversions * 10} ecu(s) par universite" if university_conversions else ""
    minimum_text = ""
    if reinforcements - university_conversions < MIN_REINFORCEMENT_REGIMENTS_PER_TURN:
        missing = MIN_REINFORCEMENT_REGIMENTS_PER_TURN - (reinforcements - university_conversions)
        for _ in range(missing):
            rng.choice(owned).regiments += 1
        minimum_text = f", +{missing} regiment(s) minimum garanti(s)"
    return ReinforcementReport(
        "renforts",
        f"Joueur {player + 1}: {reinforcements} renforts recus ({base_reinforcements} pour "
        f"{controlled_territories} territoire(s) controle(s), arrondi superieur, plafond de base "
        f"{MAX_REINFORCEMENTS_PER_TURN}{bonus_text}{bonus_5_text}{religion_text}{ai_bonus_text}; "
        f"{ultra_owned} territoire(s) +3, {bonus_5_owned} territoire(s) +5{fortress_text}{university_text}{minimum_text}).",
    )


# ----------------------------------------------------------------------
# Deplacements de fin de tour
# ----------------------------------------------------------------------

def get_end_turn_move_limit(state: GameState, player: Optional[int] = None) -> int:
    player = state.current_player if player is None else player
    if count_player_territories(state, player) >= EXPANDED_END_TURN_MOVE_TERRITORY_THRESHOLD:
        return EXPANDED_END_TURN_MOVES
    return MAX_END_TURN_MOVES


def can_move_between(state: GameState, src: Territory, dst: Territory) -> bool:
    if src.id == dst.id:
        return False
    if src.owner != state.current_player or dst.owner != state.current_player:
        return False
    visited = set()
    stack = [src.id]
    while stack:
        territory_id = stack.pop()
        if territory_id == dst.id:
            return True
        if territory_id in visited:
            continue
        visited.add(territory_id)
        for neighbor_id in state.territories[territory_id].neighbors:
            neighbor = state.territories[neighbor_id]
            if neighbor.owner == state.current_player and neighbor_id not in visited:
                stack.append(neighbor_id)
    return False


def move_one_regiment(state: GameState, src: Territory, dst: Territory) -> Tuple[bool, str]:
    """Deplace un regiment de ``src`` vers ``dst`` si les regles le permettent.

    Retourne ``(True, "ok")`` en cas de succes, sinon ``(False, code)`` ou
    ``code`` identifie la regle violee : "limite", "proprietaire",
    "meme_territoire", "garnison", "continuite". L'appelant gere l'affichage
    et l'eventuelle fin de tour automatique (regle d'interface, pas de jeu).
    """
    move_limit = get_end_turn_move_limit(state)
    if state.turn_move_count >= move_limit:
        return False, "limite"
    if src.owner != state.current_player or dst.owner != state.current_player:
        return False, "proprietaire"
    if src.id == dst.id:
        return False, "meme_territoire"
    if src.regiments <= 1:
        return False, "garnison"
    if not can_move_between(state, src, dst):
        return False, "continuite"
    src.regiments -= 1
    dst.regiments += 1
    state.turn_move_count += 1
    return True, "ok"


# ----------------------------------------------------------------------
# Victoire
# ----------------------------------------------------------------------

def get_eternal_ally_patron(state: GameState) -> Optional[int]:
    """Qui tient le Serment d'Orvane, et donc l'allie definitif."""
    return get_wonder_controller(state, "orvane_oath")


def release_stale_eternal_ally(state: GameState) -> None:
    """Rompt le serment devenu caduc : la place se rouvre au prochain venu.

    Deux facons de le rompre : l'allie disparait, ou le Serment d'Orvane
    change de mains — qui perd la merveille perd son allie, et le nouveau
    controleur devra attendre une naissance.

    Appele au seul moment ou la question se pose, la naissance d'un joueur :
    un allie tout juste ne n'a pas encore recu ses territoires et ne doit pas
    passer pour mort.
    """
    ally = getattr(state, "eternal_ally_player", None)
    if ally is None:
        return
    patron = get_eternal_ally_patron(state)
    if (
        not (0 <= ally < state.num_players)
        or not any(terr.owner == ally for terr in state.territories)
        or patron is None
        or patron != getattr(state, "eternal_ally_patron", None)
    ):
        state.eternal_ally_player = None
        state.eternal_ally_patron = None


def get_eternal_ally(state: GameState) -> Optional[int]:
    """L'allie definitif en vigueur.

    Le serment lie un allie a un patron precis : des que le Serment d'Orvane
    quitte les mains de celui qui l'a recu, l'alliance tombe.

    Il se tait aussi quand il ne reste que deux joueurs IA sur la carte,
    comme les chancelleries : plus d'alliance, plus de bloc de victoire. Le
    serment reste noue et reprend si un troisieme joueur IA reapparait.
    """
    ally = getattr(state, "eternal_ally_player", None)
    if ally is None:
        return None
    patron = get_eternal_ally_patron(state)
    if patron is None or patron == ally:
        return None
    if patron != getattr(state, "eternal_ally_patron", None):
        return None
    if count_ai_players_on_map(state) < ETERNAL_ALLY_MIN_AI_PLAYERS:
        return None
    return ally


def bind_eternal_ally_if_possible(state: GameState, new_player: int) -> Optional[str]:
    """Attache au Serment d'Orvane un joueur ne en cours de partie.

    Un seul allie a la fois : tant que le precedent vit, les nouveaux venus
    restent libres. Sans controleur du Serment, personne ne prete serment.
    """
    patron = get_eternal_ally_patron(state)
    if patron is None or patron == new_player:
        return None
    release_stale_eternal_ally(state)
    if getattr(state, "eternal_ally_player", None) is not None:
        return None
    state.eternal_ally_player = new_player
    state.eternal_ally_patron = patron
    message = (
        f"Tour {state.turn}: J{new_player + 1} prete le Serment d'Orvane a J{patron + 1} : "
        "allie definitif, leurs reussites ne comptent plus que pour un."
    )
    record_major_event(state, message)
    return message


def get_victory_bloc(state: GameState, player: int) -> Tuple[int, ...]:
    """Le joueur et, s'il tient le Serment d'Orvane, son allie definitif."""
    ally = get_eternal_ally(state)
    if ally is not None and player == get_eternal_ally_patron(state):
        return (player, ally)
    return (player,)


def is_eternal_ally(state: GameState, player: int) -> bool:
    return get_eternal_ally(state) == player


def get_union_members(state: GameState, player: int) -> Set[int]:
    # Les unions sont une mecanique abandonnee : chaque joueur est seul.
    return {player} if isinstance(player, int) and player >= 0 else set()


def get_human_union_champions(state: GameState, player: int) -> List[int]:
    if state.final_duel_active or not is_human_player_id(state, player):
        return []
    members = get_union_members(state, player)
    champions = sorted(member for member in members if is_human_player_id(state, member))
    return champions if len(champions) >= 2 else []


def maybe_start_final_duel(state: GameState, winner: int) -> bool:
    champions = get_human_union_champions(state, winner)
    if len(champions) < 2:
        return False
    # Inatteignable tant que get_union_members renvoie {player} (unions
    # abandonnees) : le corps de x45 n'est pas porte pour ne pas trainer du
    # code mort. Si les unions reviennent un jour, porter x45:11066.
    raise NotImplementedError("Duel final par union humaine : mecanique abandonnee dans x45.")


def find_domination_candidate(
    state: GameState,
    owners: Set[int],
    measure,
    ratio_human: int,
    ratio_ai: int,
    minimum: int,
) -> Optional[Tuple[int, int, int, int]]:
    """Le joueur qui ecrase tous ses rivaux sur une mesure (culture, science).

    Retourne ``(joueur, sa valeur, celle du meilleur rival, rapport exige)``,
    ou ``None``. Le rapport ne suffit pas : sans plancher, des rivaux a zero
    donneraient la victoire des le premier tour.
    """
    for owner in sorted(owners):
        value = measure(state, owner)
        if value < minimum:
            continue
        rivals = [
            rival for rival in owners
            if rival != owner and not is_onu_player(state, rival)
        ]
        if not rivals:
            continue
        ratio = ratio_ai if is_ai_player(state, owner) else ratio_human
        best_rival_value = max(measure(state, rival) for rival in rivals)
        if value >= ratio * best_rival_value:
            return owner, value, best_rival_value, ratio
    return None


# ----------------------------------------------------------------------
# Paliers de victoire
# ----------------------------------------------------------------------

# Les six conditions de victoire, devenues des paliers : chacune ne se
# franchit qu'une fois dans la partie, donne un point de victoire a son
# auteur, puis se ferme definitivement.
#
# Elles ne sont plus ouvertes toutes ensemble : la partie n'en vise qu'une a
# la fois, l'objectif en cours, tire au sort au debut de la partie puis
# apres chaque palier parmi celles qui restent. Voir
# ``draw_victory_objective``.
VICTORY_CONDITIONS = (
    "lieux_sacres",
    "religion",
    "culture",
    "science",
    "territoires",
    "dores",
)
# Le nom de chaque condition, pour les annonces du moteur.
VICTORY_CONDITION_LABELS = {
    "lieux_sacres": "les lieux sacres",
    "religion": "la religion",
    "culture": "la culture",
    "science": "la science",
    "territoires": "les territoires",
    "dores": "les territoires dores",
}
# Ce qu'il faut faire pour franchir chaque palier, en une ligne : l'annonce
# de l'objectif doit se suffire a elle-meme.
VICTORY_CONDITION_GOALS = {
    "lieux_sacres": "controler tous les lieux sacres de la carte",
    "religion": "etendre sa foi sur les trois quarts des territoires",
    "culture": "ecraser la culture de tous ses rivaux",
    "science": "ecraser la science de tous ses rivaux",
    "territoires": "controler les trois quarts des territoires",
    "dores": "controler les quatre territoires dores",
}
# Plus aucune condition n'est facultative : chacune est tiree comme les
# autres et doit tomber pour que la suivante s'ouvre. La religion l'etait
# tant qu'elle exigeait les neuf dixiemes de la carte ; ramenee aux trois
# quarts, et comptant desormais les religions conquerantes de son porteur,
# elle est atteignable comme les cinq autres.
#
# La conquete totale n'est pas un palier : les trois quarts des territoires
# en sont deja un, et tenir toute la carte acheve de toute facon la partie
# (cf. evaluate_winner).
OPTIONAL_VICTORY_CONDITIONS = ()
REQUIRED_VICTORY_CONDITIONS = tuple(
    condition for condition in VICTORY_CONDITIONS
    if condition not in OPTIONAL_VICTORY_CONDITIONS
)


def get_crossed_victory_conditions(state: GameState) -> Set[str]:
    return {
        str(palier.get("condition"))
        for palier in getattr(state, "victory_milestones", [])
        if str(palier.get("condition")) in VICTORY_CONDITIONS
    }


def is_optional_victory_condition(condition: Optional[str]) -> bool:
    """Ce palier rapporte un point, mais n'a pas a tomber pour finir la partie."""
    return condition in OPTIONAL_VICTORY_CONDITIONS


def get_remaining_victory_conditions(state: GameState) -> List[str]:
    """Tous les paliers encore ouverts, facultatifs compris."""
    crossed = get_crossed_victory_conditions(state)
    return [condition for condition in VICTORY_CONDITIONS if condition not in crossed]


def get_remaining_required_victory_conditions(state: GameState) -> List[str]:
    """Les paliers dont la chute mettra fin a la partie."""
    crossed = get_crossed_victory_conditions(state)
    return [
        condition for condition in REQUIRED_VICTORY_CONDITIONS
        if condition not in crossed
    ]


# ----------------------------------------------------------------------
# L'objectif en cours
# ----------------------------------------------------------------------
#
# Une partie ne vise jamais deux conditions a la fois. Au debut, le
# programme en tire une au sort et l'annonce : c'est l'objectif. Le premier
# joueur qui le remplit franchit un palier — point de victoire, scission
# generale, condition fermee, exactement comme avant — puis le programme
# tire l'objectif suivant parmi les conditions qui restent, et ainsi de
# suite jusqu'a la derniere.
#
# Tant qu'une condition n'est pas l'objectif en cours, la remplir ne
# rapporte rien : elle attend son tour.


def _victory_objective_rng(state: GameState) -> random.Random:
    """Le tirage de l'objectif, independant de l'aleatoire partage.

    Piocher dans le ``rng`` de la partie decalerait tout ce qui suit (les
    tests de parite rejouent la meme partie des deux cotes avec le meme
    germe). La graine se deduit donc de la partie elle-meme : sa carte, ses
    territoires dores — tires au hasard a la mise en place, donc propres a
    chaque partie —, le tour et le nombre de paliers deja franchis. Le
    tirage reste ainsi reproductible et different d'une partie a l'autre.
    """
    empreinte = (
        len(state.territories),
        int(getattr(state, "num_players", 0) or 0),
        tuple(sorted(int(tid) for tid in getattr(state, "golden_territory_ids", ()))),
        tuple(sorted(int(tid) for tid in getattr(state, "sanctuary_territory_ids", ()))),
        int(getattr(state, "turn", 0) or 0),
        len(getattr(state, "victory_milestones", ())),
    )
    return random.Random(repr(empreinte))


def get_current_victory_objective(state: GameState) -> Optional[str]:
    """La seule condition de victoire ouverte a cet instant, ou ``None``.

    ``None`` signifie qu'il n'y a plus rien a viser : toutes les conditions
    sont tombees, la partie s'acheve.
    """
    objectif = getattr(state, "victory_objective", None)
    if objectif in get_remaining_victory_conditions(state):
        return str(objectif)
    return None


def draw_victory_objective(state: GameState) -> Optional[str]:
    """Tire au sort l'objectif suivant parmi les conditions encore ouvertes.

    Rend la condition tiree, ou ``None`` s'il n'en reste aucune.
    """
    restantes = get_remaining_victory_conditions(state)
    if not restantes:
        state.victory_objective = None
        return None
    choisi = _victory_objective_rng(state).choice(restantes)
    state.victory_objective = choisi
    state.victory_objective_turn = int(getattr(state, "turn", 0) or 0)
    return choisi


def ensure_victory_objective(state: GameState) -> Optional[str]:
    """L'objectif en cours, tire au besoin.

    Une partie commencee avant cette regle, ou chargee d'une vieille
    sauvegarde, n'en a pas : le premier passage lui en donne un.
    """
    objectif = get_current_victory_objective(state)
    if objectif is not None:
        return objectif
    return draw_victory_objective(state)


def describe_victory_objective(condition: Optional[str]) -> str:
    """L'objectif en une phrase, pour les annonces."""
    if condition is None:
        return "aucun objectif a viser : la partie s'acheve"
    libelle = VICTORY_CONDITION_LABELS.get(condition, condition)
    but = VICTORY_CONDITION_GOALS.get(condition)
    return f"{libelle} — {but}" if but else str(libelle)


def announce_victory_objective(state: GameState, condition: Optional[str], debut: bool = False) -> None:
    """Inscrit l'objectif dans les evenements majeurs : il doit se voir."""
    if condition is None:
        return
    restantes = len(get_remaining_victory_conditions(state))
    total = len(VICTORY_CONDITIONS)
    rang = total - restantes + 1
    tete = "OBJECTIF DE LA PARTIE" if debut else "NOUVEL OBJECTIF"
    record_major_event(state, (
        f"Tour {state.turn}: {tete} ({rang}/{total}) — "
        f"{describe_victory_objective(condition)}. "
        "C'est la seule condition de victoire ouverte : le premier qui la "
        "remplit marque le point, et le programme en tire une autre."
    ))


def start_victory_objective(state: GameState) -> Optional[str]:
    """Pose et annonce le premier objectif, au debut de la partie."""
    condition = draw_victory_objective(state)
    announce_victory_objective(state, condition, debut=True)
    return condition


def get_victory_points(state: GameState, player: int) -> int:
    return sum(
        1 for palier in getattr(state, "victory_milestones", [])
        if palier.get("joueur") == player
    )


def get_victory_point_table(state: GameState) -> Dict[int, int]:
    """Les points de victoire de chacun, par ordre de joueur."""
    table: Dict[int, int] = {}
    for palier in getattr(state, "victory_milestones", []):
        joueur = palier.get("joueur")
        if isinstance(joueur, int) and joueur >= 0:
            table[joueur] = table.get(joueur, 0) + 1
    return table


def get_victory_majority_threshold() -> int:
    """Plus de la moitie des paliers : 4 sur 6. Personne ne peut plus rattraper."""
    return len(VICTORY_CONDITIONS) // 2 + 1


def get_victory_candidates(state: GameState) -> List[int]:
    """Les joueurs qui concourent au decompte des paliers.

    Tous ceux qui tiennent encore la carte, et tous ceux qui ont franchi un
    palier, meme elimines depuis : le vainqueur est celui qui a franchi le
    plus de paliers, quoi qu'il soit advenu de son empire. L'ONU ne concourt
    pas, et l'allie definitif concourt sous la banniere de son patron.
    """
    joueurs = set(get_active_players(state))
    for palier in getattr(state, "victory_milestones", []):
        joueur = palier.get("joueur")
        if isinstance(joueur, int) and joueur >= 0:
            joueurs.add(joueur)
    ally = get_eternal_ally(state)
    return sorted(
        player for player in joueurs
        if not is_onu_player(state, player) and player != ally
    )


def get_victory_majority_holder(state: GameState) -> Optional[int]:
    """Le joueur dont le bloc tient deja plus de la moitie des paliers.

    Sa victoire finale est acquise : meme en raflant tous les paliers
    restants, aucun rival ne peut l'egaler. La partie s'arrete la — meme
    s'il a ete elimine entre-temps.
    """
    seuil = get_victory_majority_threshold()
    for player in get_victory_candidates(state):
        bloc = get_victory_bloc(state, player)
        if sum(get_victory_points(state, member) for member in bloc) >= seuil:
            return player
    return None


def get_bloc_owning_everything(state: GameState) -> Optional[int]:
    """Le joueur dont le bloc tient toute la carte, s'il existe."""
    owners = {terr.owner for terr in state.territories if terr.owner >= 0}
    if len(owners) != 1 or any(terr.owner < 0 for terr in state.territories):
        # Un seul proprietaire visible ne suffit pas : l'ONU compte aussi.
        eternal_ally = get_eternal_ally(state)
        for owner in sorted(owners):
            if owner == eternal_ally:
                continue
            bloc = get_victory_bloc(state, owner)
            if all(terr.owner in bloc for terr in state.territories):
                return owner
        return None
    return next(iter(owners))


def find_satisfied_victory_conditions(state: GameState) -> List[Tuple[str, int, str]]:
    """Toutes les conditions de victoire remplies a cet instant.

    Retourne ``(condition, joueur, raison)``. Tout se compte par bloc : le
    Serment d'Orvane fond l'allie definitif dans son patron, et l'allie ne
    concourt pas pour son propre compte.
    """
    owners = {t.owner for t in state.territories if t.owner >= 0}
    if not owners:
        return []

    satisfied: List[Tuple[str, int, str]] = []
    eternal_ally = get_eternal_ally(state)
    candidates = {owner for owner in owners if owner != eternal_ally}
    ally_note = (
        f" (avec son allie definitif J{eternal_ally + 1})"
        if eternal_ally is not None else ""
    )

    def bloc_note(bloc: Tuple[int, ...]) -> str:
        return ally_note if len(bloc) > 1 else ""

    required_holy_sites = get_required_holy_site_count_for_victory(state)
    if is_holy_site_victory_active(state):
        for owner in sorted(candidates):
            bloc = get_victory_bloc(state, owner)
            holy_count = sum(get_controlled_holy_site_count(state, member) for member in bloc)
            if holy_count >= required_holy_sites:
                satisfied.append((
                    "lieux_sacres", owner,
                    f"controle les {required_holy_sites} lieux sacres" + bloc_note(bloc),
                ))
                break

    map_size = len(state.territories)
    # La foi d'un joueur : sa religion nationale, et les religions
    # conquerantes dont il tient la merveille. Celle d'un allie definitif
    # compte pour son patron, comme tout le reste du bloc.
    for owner in sorted(candidates):
        required_influence = get_required_influence_count_for_religion_victory(state, owner)
        if required_influence <= 0:
            continue
        bloc = get_victory_bloc(state, owner)
        mesure = get_victory_religion_influence(state, bloc)
        if mesure is None:
            continue
        religion_id, porteur, influence_count = mesure
        if influence_count >= required_influence:
            porte_par = f" (portee par J{porteur + 1})" if porteur != owner else ""
            satisfied.append((
                "religion", owner,
                f"a etendu sa foi — {get_religion_name(state, religion_id)} en tete — "
                f"sur 3/4 des territoires ({influence_count}/{map_size}){porte_par}"
                + bloc_note(bloc),
            ))
            break

    for condition, label, measure, ratio_human, ratio_ai, minimum in (
        ("culture", "culture", calculate_player_culture,
         CULTURE_VICTORY_RATIO, AI_CULTURE_VICTORY_RATIO, CULTURE_VICTORY_MIN_POINTS),
        ("science", "science", get_player_science,
         SCIENCE_VICTORY_RATIO, AI_SCIENCE_VICTORY_RATIO, SCIENCE_VICTORY_MIN_POINTS),
    ):
        def bloc_measure(st: GameState, owner: int, measure=measure) -> int:
            return sum(measure(st, member) for member in get_victory_bloc(st, owner))

        candidate = find_domination_candidate(
            state, candidates, bloc_measure, ratio_human, ratio_ai, minimum,
        )
        if candidate is None:
            continue
        owner, value, best_rival_value, ratio = candidate
        satisfied.append((
            condition, owner,
            f"ecrase la {label} de tous ses rivaux : {value} points, "
            f"soit au moins {ratio} fois le meilleur adversaire ({best_rival_value})"
            + bloc_note(get_victory_bloc(state, owner)),
        ))

    total_territories = len(state.territories)
    threshold = math.ceil(total_territories * 0.75)
    for owner in sorted(candidates):
        bloc = get_victory_bloc(state, owner)
        owned_count = sum(1 for t in state.territories if t.owner in bloc)
        if owned_count >= threshold:
            satisfied.append((
                "territoires", owner,
                f"controle au moins les 3/4 des territoires ({owned_count}/{total_territories})"
                + bloc_note(bloc),
            ))
            break

    if len(state.golden_territory_ids) == 4:
        for owner in sorted(candidates):
            bloc = get_victory_bloc(state, owner)
            if all(
                0 <= tid < len(state.territories) and state.territories[tid].owner in bloc
                for tid in state.golden_territory_ids
            ):
                satisfied.append((
                    "dores", owner,
                    "controle les 4 territoires dores" + bloc_note(bloc),
                ))
                break

    return satisfied


def get_split_origin_territory_id(state: GameState, player: int) -> Optional[int]:
    """D'ou se mesure l'eloignement quand un empire se coupe en deux.

    La capitale, ordinaire ou marchande. A defaut — elle peut etre tombee,
    et la version simplifiee n'en connait aucune — le territoire le mieux
    garni en regiments fait office de coeur d'empire.
    """
    capital_id = get_active_regular_capital_id_for_player(state, player)
    if capital_id is not None:
        return capital_id
    if is_commercial_city_player(state, player):
        capital_id = get_commercial_city_capital_id(state, player)
        if (
            capital_id is not None
            and 0 <= capital_id < len(state.territories)
            and state.territories[capital_id].owner == player
        ):
            return capital_id
    owned = [terr for terr in state.territories if terr.owner == player]
    if not owned:
        return None
    return max(owned, key=lambda terr: (terr.regiments, -terr.id)).id


def choose_farthest_territories_from_capital(
    state: GameState, player: int, count: int,
) -> List[Territory]:
    """Les ``count`` territoires du joueur les plus loin de sa capitale.

    L'eloignement se compte en sauts *a l'interieur de l'empire* : une
    province coupee du coeur par une terre etrangere ou par la mer est hors
    d'atteinte, donc plus lointaine que tout. La capitale, a distance nulle,
    est toujours la derniere a partir : celui qui se scinde garde son siege.
    """
    owned_ids = [terr.id for terr in state.territories if terr.owner == player]
    if count <= 0 or not owned_ids:
        return []

    owned_set = set(owned_ids)
    origin_id = get_split_origin_territory_id(state, player)
    distances: Dict[int, int] = {}
    if origin_id is not None and origin_id in owned_set:
        distances[origin_id] = 0
        frontier = [origin_id]
        while frontier:
            suivants: List[int] = []
            for tid in frontier:
                for neighbor_id in state.territories[tid].neighbors:
                    if neighbor_id in owned_set and neighbor_id not in distances:
                        distances[neighbor_id] = distances[tid] + 1
                        suivants.append(neighbor_id)
            frontier = suivants

    injoignable = len(owned_ids) + 1
    ordre = sorted(owned_ids, key=lambda tid: (-distances.get(tid, injoignable), tid))
    return [state.territories[tid] for tid in ordre[: min(count, len(owned_ids))]]


def split_empire_after_milestone(
    state: GameState, player: int, rng=random,
) -> Optional[dict]:
    """Ampute d'un tiers l'empire d'un joueur, quand un palier vient de tomber.

    Un premier palier franchi lancait son auteur vers tous les suivants :
    l'avance qui l'avait porte la ne faisait que grandir. Desormais elle se
    paie, et toute la carte avec lui (cf.
    ``split_all_empires_after_milestone``). Le tiers de l'empire le plus
    eloigne de la capitale fait secession et passe a un nouveau joueur IA,
    qui emporte la moitie du tresor — autant de perdu pour son ancien
    maitre — et le meme niveau de science, que l'ancien maitre conserve
    aussi. La culture ne se partage
    pas : elle se recompte de part et d'autre a partir des amenagements
    restes sur les territoires de chacun.

    Le point de victoire, lui, reste acquis a celui qui l'a decroche.

    Retourne le detail de la scission, ou ``None`` si l'empire etait trop
    petit pour se couper.
    """
    # Regle dictee : un paradis fiscal ne se coupe pas en deux sur un
    # palier. Hors de la guerre, il ne perd rien.
    if is_tax_haven_protected_player(state, player):
        return None
    owned = [terr for terr in state.territories if terr.owner == player]
    if len(owned) < MILESTONE_SPLIT_MIN_TERRITORIES:
        # Un petit empire n'est pas coupe : il y laisserait l'essentiel.
        return None
    secession = choose_farthest_territories_from_capital(state, player, len(owned) // 3)
    if not secession:
        return None

    new_player, _returning_human = allocate_rebel_player(state, rng)
    for terr in secession:
        terr.owner = new_player

    money = state.player_money.get(player, 0)
    part = money // 2
    state.player_money[player] = money - part
    state.player_money[new_player] = part
    state.player_science[new_player] = state.player_science.get(player, 0)

    refresh_eliminated_human_players(state)
    return {
        "joueur": int(player),
        "nouveau_joueur": int(new_player),
        "territoires": len(secession),
        "restants": len(owned) - len(secession),
        "argent": int(part),
        "science": int(state.player_science[new_player]),
    }


def split_all_empires_after_milestone(
    state: GameState, author: int, rng=random,
) -> List[dict]:
    """Ampute d'un tiers tous les empires de la carte, celui de l'auteur d'abord.

    Un palier franchi ne coute plus seulement a celui qui le decroche : il
    rebat la carte entiere. Chaque empire — humain, IA, nation, Cite
    commercante et ONU comprises — laisse partir son tiers le plus eloigne
    de sa capitale vers un nouveau joueur IA, avec la moitie de son tresor
    et le meme niveau de science. Autant de nouveaux joueurs que d'empires
    coupes. Seuls echappent les empires de moins de trois territoires.

    Les joueurs nes de la scission ne se scindent pas a leur tour : la liste
    des empires est arretee avant la premiere coupe.
    """
    empires = [author] + [
        player for player in get_active_players(state) if player != author
    ]
    scissions: List[dict] = []
    for player in empires:
        scission = split_empire_after_milestone(state, player, rng)
        if scission:
            scissions.append(scission)
    return scissions


def register_victory_milestones(state: GameState, rng=random) -> List[dict]:
    """Enregistre le palier franchi et distribue le point.

    Seul compte l'objectif en cours : c'est la seule condition ouverte, et
    remplir une autre ne rapporte rien tant qu'elle n'a pas ete tiree. Un
    palier franchi ne se rejoue jamais ; l'objectif suivant est tire dans la
    foulee parmi les conditions qui restent.

    Chaque palier franchi ampute d'un tiers tous les empires de la carte, sauf
    celui qui met fin a la partie : voir
    ``split_all_empires_after_milestone``.
    """
    objectif = get_current_victory_objective(state)
    if objectif is None:
        # Une partie deja decidee ne vise plus rien : inutile de lui tirer
        # un objectif de plus, qui ne serait annonce a personne.
        if get_victory_majority_holder(state) is not None:
            return []
        objectif = draw_victory_objective(state)
        if objectif is None:
            return []
    crossed = get_crossed_victory_conditions(state)
    nouveaux: List[dict] = []
    for condition, owner, reason in find_satisfied_victory_conditions(state):
        if condition != objectif or condition in crossed:
            continue
        crossed.add(condition)
        palier = {
            "condition": condition,
            "joueur": int(owner),
            "tour": int(state.turn),
            "raison": reason,
            "facultatif": is_optional_victory_condition(condition),
        }
        state.victory_milestones.append(palier)
        nouveaux.append(palier)
        restants = len([
            reste for reste in REQUIRED_VICTORY_CONDITIONS if reste not in crossed
        ])
        majorite = get_victory_majority_holder(state) is not None
        if majorite:
            suite = (
                f"Il tient la majorite des paliers ({get_victory_majority_threshold()} "
                f"sur {len(VICTORY_CONDITIONS)}) : sa victoire finale est acquise, la partie s'acheve."
            )
        elif restants:
            suite = f"Ce palier est ferme ; il en reste {restants} a franchir."
        else:
            suite = (
                "C'etait le dernier palier necessaire : la partie s'acheve."
            )
        record_major_event(state, (
            f"Tour {state.turn}: PALIER DE VICTOIRE pour J{owner + 1}, il {reason}. "
            f"Il marque un point de victoire ({get_victory_points(state, owner)} au total). "
            + suite
        ))
        # La partie continue : le palier se paie d'une scission generale.
        # Inutile d'amputer la carte de celui qui vient de gagner,
        # ni celle d'un bloc qui tient tout — la partie s'acheve dans les
        # deux cas.
        if restants and not majorite and get_bloc_owning_everything(state) is None:
            scissions = split_all_empires_after_milestone(state, owner, rng)
            if scissions:
                palier["scissions"] = scissions
            scission = next(
                (detail for detail in scissions if detail["joueur"] == owner), None,
            )
            if scission:
                palier["scission"] = scission
                record_major_event(state, (
                    f"Tour {state.turn}: SCISSION DE L'EMPIRE de J{owner + 1} apres son palier. "
                    f"{scission['territoires']} territoire(s), le tiers le plus eloigne de sa "
                    f"capitale, font secession et forment J{scission['nouveau_joueur'] + 1} (IA), "
                    f"qui emporte {scission['argent']} ecu(s) et le meme niveau de science "
                    f"({scission['science']}). J{owner + 1} garde sa capitale, "
                    f"{scission['restants']} territoire(s) et son point de victoire."
                ))
            autres = [
                detail for detail in scissions if detail["joueur"] != owner
            ]
            if autres:
                detail_texte = " | ".join(
                    f"J{detail['joueur'] + 1} -> J{detail['nouveau_joueur'] + 1} "
                    f"({detail['territoires']} territoire(s), {detail['argent']} ecu(s))"
                    for detail in autres
                )
                record_major_event(state, (
                    f"Tour {state.turn}: SCISSION GENERALE dans la foulee du palier : "
                    f"tous les autres empires perdent aussi un tiers de leurs territoires, chacun donnant "
                    f"naissance a un joueur IA. {detail_texte}"
                ))
        # L'objectif est tombe : le programme en tire un autre parmi ceux
        # qui restent, et la partie repart sur celui-la. Inutile si elle
        # s'acheve ici.
        if not majorite:
            suivant = draw_victory_objective(state)
            palier["objectif_suivant"] = suivant
            announce_victory_objective(state, suivant)
        else:
            state.victory_objective = None
        break
    return nouveaux


def get_victory_ranking(state: GameState) -> List[dict]:
    """Le classement final au decompte des paliers, le vainqueur en tete.

    Le critere est le nombre de paliers franchis (ceux de l'allie definitif
    comptant pour son patron). A egalite seulement : le plus grand empire,
    puis le premier a avoir franchi un palier. Un joueur elimine garde ses
    paliers et peut l'emporter.
    """
    premier_palier: Dict[int, int] = {}
    for index, palier in enumerate(getattr(state, "victory_milestones", [])):
        premier_palier.setdefault(palier.get("joueur"), index)
    dernier = len(getattr(state, "victory_milestones", []))
    lignes = []
    for player in get_victory_candidates(state):
        bloc = get_victory_bloc(state, player)
        points = sum(get_victory_points(state, member) for member in bloc)
        territoires = sum(1 for terr in state.territories if terr.owner in bloc)
        premier = min(premier_palier.get(member, dernier) for member in bloc)
        lignes.append({
            "joueur": int(player),
            "bloc": [int(member) for member in bloc],
            "points": int(points),
            "territoires": int(territoires),
            "elimine": territoires == 0,
            "_cle": (points, territoires, -premier, -player),
        })
    lignes.sort(key=lambda ligne: ligne["_cle"], reverse=True)
    for ligne in lignes:
        del ligne["_cle"]
    return lignes


def get_victory_point_leader(state: GameState) -> Optional[Tuple[int, str]]:
    """Qui l'emporte : celui qui a franchi le plus de paliers.

    A egalite de paliers, le plus grand empire l'emporte ; puis, s'il le faut,
    le premier a avoir franchi un palier.
    """
    classement = get_victory_ranking(state)
    if not classement:
        return None
    tete = classement[0]
    gagnant, points, territoires = tete["joueur"], tete["points"], tete["territoires"]
    total = len(VICTORY_CONDITIONS)
    if points <= 0:
        return gagnant, (
            f"remporte la partie sans palier a son actif, avec le plus grand "
            f"empire ({territoires} territoires)"
        )
    ex_aequo = len(classement) > 1 and classement[1]["points"] == points
    empire = (
        "bien que son empire ait disparu" if territoires == 0
        else f"avec {territoires} territoires"
    )
    departage = " (a egalite de paliers, departage par la taille de l'empire)" if ex_aequo else ""
    return gagnant, (
        f"remporte la partie au decompte des paliers : {points} palier(s) "
        f"franchi(s) sur {total}, {empire}{departage}"
    )


def evaluate_winner(state: GameState) -> Tuple[Optional[int], str]:
    """Le vainqueur de la partie, s'il y en a un, et la raison.

    Les conditions de victoire sont des paliers : chacune se franchit une
    seule fois, donne un point de victoire, puis se ferme. La partie se
    poursuit tant qu'il reste un palier *necessaire* a prendre — la religion
    rapporte son point sans rien exiger — ou tant
    qu'il reste plus d'un bloc sur la carte. Le vainqueur est celui qui
    compte le plus de points de victoire.

    Enregistre au passage les paliers franchis : c'est le seul endroit du
    moteur ou la question se pose, et tous les appelants en profitent.
    """
    owners = {t.owner for t in state.territories if t.owner >= 0}
    if not owners:
        return None, ""
    if state.final_duel_active and state.final_duel_champions:
        champions = list(state.final_duel_champions or [])
        alive_champions = [
            champion for champion in champions
            if any(t.owner == champion for t in state.territories)
        ]
        eliminated_champions = [champion for champion in champions if champion not in alive_champions]
        if not eliminated_champions:
            return None, ""

        eliminated_label = ", ".join(f"J{champion + 1}" for champion in eliminated_champions)
        pending_winner = state.final_duel_pending_winner
        if pending_winner in alive_champions:
            return pending_winner, f"a provoque la disparition du champion {eliminated_label} dans la finale"

        if len(alive_champions) == 1:
            return alive_champions[0], f"reste seul champion apres la disparition de {eliminated_label}"

        def bloc_size(champion: int) -> int:
            return sum(
                1 for terr in state.territories
                if state.final_duel_alliances.get(
                    terr.owner, terr.owner if terr.owner in champions else None,
                ) == champion
            )

        winner = max(alive_champions, key=lambda champion: (bloc_size(champion), -champion))
        return winner, f"gagne la finale apres la disparition de {eliminated_label}"

    register_victory_milestones(state)

    majoritaire = get_victory_majority_holder(state)
    if (
        majoritaire is None
        and get_remaining_required_victory_conditions(state)
        and get_bloc_owning_everything(state) is None
    ):
        return None, ""

    leader = get_victory_point_leader(state)
    if leader is None:
        return None, ""
    winner, reason = leader
    if majoritaire is not None and winner == majoritaire:
        points = sum(
            get_victory_points(state, member) for member in get_victory_bloc(state, winner)
        )
        reason = (
            f"remporte la majorite des paliers ({points} sur {len(VICTORY_CONDITIONS)}) : "
            f"aucun rival ne peut plus le rattraper"
        )
    if maybe_start_final_duel(state, winner):
        return None, reason
    return winner, reason


def _victory_threat(
    player: int,
    bloc: Tuple[int, ...],
    kind: str,
    label: str,
    value: int,
    required: int,
    imminent: bool,
    detail: str,
    notice: Optional[bool] = None,
) -> dict:
    """Une menace, sous une forme directement transmissible au client.

    ``notice`` dit si elle merite de figurer dans l'encart ; par defaut,
    c'est le chemin parcouru qui en decide. Les conditions qui se comptent
    sur les doigts (dores, lieux sacres) le disent autrement : le seuil de
    65 % y tomberait au meme endroit que l'alerte, et la menace passerait
    de l'invisibilite au cri sans transition.
    """
    return {
        "signale": bool(
            imminent if notice is None
            else notice
        ) or (notice is None and required > 0 and value / required >= VICTORY_THREAT_NOTICE_RATIO),
        "joueur": int(player),
        "bloc": [int(member) for member in bloc],
        "moyen": kind,
        "libelle": label,
        "valeur": int(value),
        "requis": int(required),
        "manque": int(max(0, required - value)),
        "progression": (value / required) if required > 0 else 0.0,
        "imminent": bool(imminent),
        "detail": detail,
    }


def get_victory_threats(
    state: GameState, notice_ratio: float = VICTORY_THREAT_NOTICE_RATIO,
) -> List[dict]:
    """Qui approche d'une victoire, et par quel moyen.

    Une entree par joueur et par condition menacee, la plus avancee d'abord.
    Tout se compte par bloc : un Serment d'Orvane fond l'allie dans son
    patron, et l'allie ne figure donc pas pour son propre compte.
    ``imminent`` marque les menaces dont il ne reste presque rien.
    """
    total = len(state.territories)
    if total <= 0:
        return []
    owners = {terr.owner for terr in state.territories if terr.owner >= 0}
    eternal_ally = get_eternal_ally(state)
    # Une seule condition est ouverte a la fois : l'objectif en cours. Les
    # autres n'ont pas encore ete tirees, ou sont deja fermees — dans les
    # deux cas elles ne menacent personne.
    objectif = get_current_victory_objective(state)
    ouverts = {objectif} if objectif else set()
    threats: List[dict] = []

    territory_threshold = math.ceil(total * 0.75)
    golden_ids = [tid for tid in state.golden_territory_ids if 0 <= tid < total]
    holy_active = is_holy_site_victory_active(state)
    required_holy_sites = get_required_holy_site_count_for_victory(state)

    for owner in sorted(owners):
        if owner == eternal_ally or is_onu_player(state, owner):
            continue
        bloc = get_victory_bloc(state, owner)
        suffix = f" avec son allie definitif J{eternal_ally + 1}" if len(bloc) > 1 else ""

        owned = sum(1 for terr in state.territories if terr.owner in bloc)
        if "territoires" in ouverts:
            threats.append(_victory_threat(
                owner, bloc, "territoires", "territoriale", owned, territory_threshold,
                territory_threshold - owned <= VICTORY_THREAT_TERRITORY_MARGIN,
                f"{owned}/{territory_threshold} territoires (3/4 de la carte){suffix}",
            ))

        if len(golden_ids) == 4 and "dores" in ouverts:
            golden = sum(1 for tid in golden_ids if state.territories[tid].owner in bloc)
            threats.append(_victory_threat(
                owner, bloc, "dores", "par les territoires dores", golden, 4,
                4 - golden <= VICTORY_THREAT_GOLDEN_MARGIN,
                f"{golden}/4 territoires dores{suffix}",
                notice=4 - golden <= 2 * VICTORY_THREAT_GOLDEN_MARGIN,
            ))

        if holy_active and required_holy_sites > 0 and "lieux_sacres" in ouverts:
            holy = sum(get_controlled_holy_site_count(state, member) for member in bloc)
            threats.append(_victory_threat(
                owner, bloc, "lieux_sacres", "par les lieux sacres", holy, required_holy_sites,
                required_holy_sites - holy <= VICTORY_THREAT_HOLY_SITE_MARGIN,
                f"{holy}/{required_holy_sites} lieux sacres{suffix}",
                notice=required_holy_sites - holy <= 2 * VICTORY_THREAT_HOLY_SITE_MARGIN,
            ))

        if "religion" in ouverts:
            required = get_required_influence_count_for_religion_victory(state, owner)
            mesure = get_victory_religion_influence(state, bloc)
            if mesure is not None and required > 0:
                religion_id, porteur_id, influence = mesure
                porteur = f" (par J{porteur_id + 1})" if porteur_id != owner else ""
                threats.append(_victory_threat(
                    owner, bloc, "religion", "religieuse", influence, required,
                    influence >= VICTORY_THREAT_IMMINENT_RATIO * required,
                    f"{get_religion_name(state, religion_id)} sur {influence}/{required} "
                    f"territoires (3/4 de la carte){porteur}",
                ))

        for kind, label, measure, ratio_human, ratio_ai, minimum in (
            ("culture", "culturelle", calculate_player_culture,
             CULTURE_VICTORY_RATIO, AI_CULTURE_VICTORY_RATIO, CULTURE_VICTORY_MIN_POINTS),
            ("science", "scientifique", get_player_science,
             SCIENCE_VICTORY_RATIO, AI_SCIENCE_VICTORY_RATIO, SCIENCE_VICTORY_MIN_POINTS),
        ):
            if kind not in ouverts:
                continue
            value = sum(measure(state, member) for member in bloc)
            rivals = [
                rival for rival in owners
                if rival not in bloc and not is_onu_player(state, rival)
            ]
            if not rivals:
                continue
            best_rival = max(
                sum(measure(state, member) for member in get_victory_bloc(state, rival))
                for rival in rivals
            )
            ratio = ratio_ai if is_ai_player(state, owner) else ratio_human
            required = max(minimum, ratio * best_rival)
            threats.append(_victory_threat(
                owner, bloc, kind, label, value, required,
                value >= VICTORY_THREAT_IMMINENT_RATIO * required,
                f"{value}/{required} points ({ratio} fois le meilleur rival, a {best_rival}){suffix}",
            ))

    retenues = [
        threat for threat in threats
        if threat["imminent"]
        or threat["signale"]
        or threat["progression"] >= notice_ratio
    ]
    retenues.sort(key=lambda threat: (-threat["progression"], threat["joueur"], threat["moyen"]))
    return retenues


def get_imminent_victory_threats(state: GameState) -> List[dict]:
    return [threat for threat in get_victory_threats(state) if threat["imminent"]]


def record_victory_threat_alerts(state: GameState) -> List[str]:
    """Tire la sonnette d'alarme pour qui touche au but.

    Repete a chaque nouveau tour tant que la menace dure : mieux vaut lasser
    que laisser gagner quelqu'un dans l'indifference generale.
    """
    messages: List[str] = []
    for threat in get_imminent_victory_threats(state):
        message = (
            f"Tour {state.turn}: ALERTE, J{threat['joueur'] + 1} touche a la victoire "
            f"{threat['libelle']} : {threat['detail']}."
        )
        record_major_event(state, message)
        messages.append(message)
    return messages


# ----------------------------------------------------------------------
# Science
# ----------------------------------------------------------------------

def get_player_science(state: GameState, player: Optional[int] = None) -> int:
    player = state.current_player if player is None else player
    if player < 0 or is_onu_player(state, player):
        return 0
    state.player_science.setdefault(player, 0)
    science = state.player_science.get(player, 0)
    if player_controls_wonder(state, player, "atlas_observatory"):
        science *= 2
    return science


def has_science_level(state: GameState, player: int, threshold: int) -> bool:
    return get_player_science(state, player) >= threshold


def can_player_attack_with_four_dice(state: GameState, player: int) -> bool:
    return has_science_level(state, player, SCIENCE_ATTACK_4_DICE_THRESHOLD)


def get_player_missile_tier(state: GameState, player: int) -> int:
    """La puissance du missile ouverte a ce joueur par sa science.

    0 : aucun missile. 1 : sur un territoire adverse voisin. 2 : jusqu'a
    ``MISSILE_RANGE_PX`` de ses propres terres. 3 : n'importe ou sur la
    carte, et le territoire est rase. La boutique (``achats.tirer_missile``)
    et la doctrine des IA lisent le meme palier.

    Seule l'entree differe : une IA ouvre le palier 1 des
    ``AI_SCIENCE_MISSILE_THRESHOLD`` points, la ou un humain en demande
    ``SCIENCE_MISSILE_THRESHOLD`` — sans quoi aucune IA n'est armee avant la
    toute fin de la partie. Un siege IA repris en main par un humain rentre
    aussitot dans le rang.
    """
    science = get_player_science(state, player)
    if science >= SCIENCE_MISSILE_TOTAL_THRESHOLD:
        return 3
    if science >= SCIENCE_MISSILE_RANGE_THRESHOLD:
        return 2
    seuil = (
        AI_SCIENCE_MISSILE_THRESHOLD if is_ai_player(state, player)
        else SCIENCE_MISSILE_THRESHOLD
    )
    if science >= seuil:
        return 1
    return 0


# ----------------------------------------------------------------------
# Culture
# ----------------------------------------------------------------------

def get_cultural_center_count(state: GameState, territory_id: int) -> int:
    return len(state.cultural_center_ages.get(territory_id, []))


def has_ruin(state: GameState, territory_id: int) -> bool:
    return territory_id in state.ruin_territory_ids


def add_ruin(state: GameState, territory_id: int) -> bool:
    """Transforme un centre culturel detruit en ruine.

    Un territoire ne porte jamais plus d'une ruine, et une ruine ne
    disparait jamais : elle suit le territoire d'un proprietaire a l'autre.
    """
    if not (0 <= territory_id < len(state.territories)):
        return False
    if territory_id in state.ruin_territory_ids:
        return False
    state.ruin_territory_ids.add(territory_id)
    return True


def get_player_ruin_count(state: GameState, player: int) -> int:
    if player < 0 or is_onu_player(state, player):
        return 0
    return sum(
        1 for tid in state.ruin_territory_ids
        if 0 <= tid < len(state.territories) and state.territories[tid].owner == player
    )


def get_cultural_center_multiplier(age: int) -> int:
    if age >= 100:
        return 10
    if age >= 40:
        return 5
    if age >= 10:
        return 2
    return 1


def calculate_territory_culture(state: GameState, territory: Territory) -> int:
    if territory.owner == state.onu_player_id:
        return 0
    ages = state.cultural_center_ages.get(territory.id, [])
    base = max(1, len(territory.neighbors))
    culture = sum(base * get_cultural_center_multiplier(age) for age in ages)
    if has_ruin(state, territory.id):
        # La ruine rend ses points fixes : ni voisins, ni anciennete.
        culture += RUIN_CULTURE
    return culture


def calculate_player_culture(state: GameState, player: int) -> int:
    if player < 0 or is_onu_player(state, player):
        return 0
    culture = sum(
        calculate_territory_culture(state, terr)
        for terr in state.territories if terr.owner == player
    )
    if player in state.last_stand_bonus_players:
        culture *= 2
    if player_controls_wonder(state, player, "thousand_voices_theatre"):
        culture *= 2
    if player_controls_wonder(state, player, "kaleth_gardens"):
        # Apport fixe du tourisme : les doubleurs ne le multiplient pas.
        culture += TOURISM_WONDER_CULTURE
    if is_apocalypse_active(state):
        culture //= APOCALYPSE_DIVISOR
    return culture


def get_culture_protection_level(state: GameState, player: int) -> int:
    culture = calculate_player_culture(state, player)
    for level in (150, 125, 100, 75, 50, 25):
        if culture >= level:
            return level
    return 0


def calculate_cultural_revolt_or_betrayal_loss_count(
    state: GameState, player: int, default_loss_count: int,
) -> int:
    protection_level = get_culture_protection_level(state, player)
    capped_losses = {25: 4, 50: 3, 75: 2, 100: 1, 125: 0, 150: 0}
    if protection_level in capped_losses:
        return min(default_loss_count, capped_losses[protection_level])
    return default_loss_count


def get_culture_protection_label(state: GameState, player: int) -> str:
    culture = calculate_player_culture(state, player)
    level = get_culture_protection_level(state, player)
    if level >= 150:
        return f"culture {culture}, immunite totale"
    if level >= 125:
        return f"culture {culture}, pertes revolte/trahison annulees, revolution limitee a 1/10"
    if level >= 100:
        return f"culture {culture}, pertes revolte/trahison limitees a 1, revolution limitee a 1/7"
    if level >= 75:
        return f"culture {culture}, pertes revolte/trahison limitees a 2, revolution limitee a 1/6"
    if level >= 50:
        return f"culture {culture}, pertes revolte/trahison limitees a 3, revolution limitee a 1/5"
    if level >= 25:
        return f"culture {culture}, pertes revolte/trahison limitees a 4, revolution limitee a 1/4"
    return f"culture {culture}, aucune protection culturelle"


def get_culture_protection_suffix(state: GameState, player: int) -> str:
    """Le rappel de protection culturelle colle a un message d'evenement.

    Vide en version simplifiee : sans culture, « culture 0, aucune protection
    culturelle » n'aurait aucun sens a l'ecran.
    """
    if is_simple_mode(state):
        return ""
    return f" ({get_culture_protection_label(state, player)})"


def has_culture_advantage(
    state: GameState, player: int, target_player: int, threshold: Optional[int] = None,
) -> bool:
    threshold = CULTURE_ADVANTAGE_THRESHOLD if threshold is None else threshold
    player_culture = calculate_player_culture(state, player)
    target_culture = calculate_player_culture(state, target_player)
    return player_culture >= threshold and player_culture >= target_culture * 3


# ----------------------------------------------------------------------
# Destruction de structures et captures speciales
# ----------------------------------------------------------------------

def _sync_legacy_industry_aliases(state: GameState) -> None:
    # Compat x45 (duck typing) : GraphicalGame maintient encore les alias
    # industry_* herites ; GameState ne les stocke pas (derives a la
    # serialisation).
    if hasattr(state, "industry_territory_ids"):
        state.industry_territory_ids = set(state.factory_territory_ids)
        state.industry_capture_counts = {
            tid: state.industrial_capture_counts.get(tid, 0)
            for tid in state.factory_territory_ids
        }


def remove_all_industrial_structures(state: GameState, territory_id: int) -> int:
    removed = 0
    for ids in (state.factory_territory_ids, state.airport_territory_ids, state.port_territory_ids):
        if territory_id in ids:
            ids.discard(territory_id)
            removed += 1
    state.industrial_capture_counts.pop(territory_id, None)
    _sync_legacy_industry_aliases(state)
    return removed


def remove_university(state: GameState, territory_id: int) -> bool:
    if territory_id not in state.university_territory_ids:
        return False
    state.university_territory_ids.discard(territory_id)
    state.university_capture_counts.pop(territory_id, None)
    state.university_ages.pop(territory_id, None)
    return True


def remove_temple(state: GameState, territory_id: int) -> bool:
    if territory_id not in state.temple_territory_ids:
        return False
    state.temple_territory_ids.discard(territory_id)
    state.temple_capture_counts.pop(territory_id, None)
    return True


def remove_fortress(state: GameState, territory_id: int) -> bool:
    if territory_id not in state.fortress_territory_ids:
        return False
    state.fortress_territory_ids.discard(territory_id)
    state.fortress_capture_counts.pop(territory_id, None)
    return True


def remove_all_cultural_centers(state: GameState, territory_id: int) -> int:
    """Rase les centres culturels d'un territoire : il en reste une ruine."""
    removed = len(state.cultural_center_ages.get(territory_id, []))
    if not removed:
        return 0
    state.cultural_center_ages.pop(territory_id, None)
    state.cultural_capture_counts.pop(territory_id, None)
    add_ruin(state, territory_id)
    return removed


def destroy_all_amenities(state: GameState, territory_id: int) -> List[str]:
    """Rase tous les amenagements d'un territoire et dit ce qui est tombe.

    Les merveilles resistent : elles ne sont pas des amenagements. La ruine
    aussi, puisque rien ne la detruit jamais — et un centre culturel rase
    ici en laisse une, comme n'importe quelle destruction de centre. Le Sol
    inviolable ne perd rien.
    """
    destroyed: List[str] = []
    if is_inviolable_ground(state, territory_id):
        return destroyed
    if remove_fortress(state, territory_id):
        destroyed.append("forteresse")
    industrial_count = remove_all_industrial_structures(state, territory_id)
    if industrial_count:
        label = "amenagement industriel" if industrial_count == 1 else "amenagements industriels"
        destroyed.append(f"{industrial_count} {label}")
    if remove_temple(state, territory_id):
        destroyed.append("temple")
    cultural_count = remove_all_cultural_centers(state, territory_id)
    if cultural_count:
        plural = "" if cultural_count == 1 else "s"
        destroyed.append(f"{cultural_count} centre{plural} culturel{plural} (reduit{plural} en ruine)")
    if remove_university(state, territory_id):
        destroyed.append("universite")
    return destroyed


def register_special_capture(state: GameState, territory_id: int) -> List[str]:
    messages: List[str] = []
    if is_inviolable_ground(state, territory_id):
        # Les captures n'usent rien sur le Sol inviolable : pas de compteur.
        return messages
    terr_name = state.territories[territory_id].name
    if territory_id in state.fortress_territory_ids:
        count = state.fortress_capture_counts.get(territory_id, 0) + 1
        if count >= SPECIAL_CAPTURE_LIMIT:
            state.fortress_territory_ids.discard(territory_id)
            state.fortress_capture_counts.pop(territory_id, None)
            messages.append(f"Forteresse de {terr_name} detruite apres 3 captures.")
        else:
            state.fortress_capture_counts[territory_id] = count
            messages.append(f"Forteresse de {terr_name}: capture {count}/3.")

    if get_industrial_structure_count(state, territory_id) > 0:
        count = state.industrial_capture_counts.get(territory_id, 0) + 1
        if count >= SPECIAL_CAPTURE_LIMIT:
            removed = remove_all_industrial_structures(state, territory_id)
            label = "amenagement industriel" if removed == 1 else "amenagements industriels"
            messages.append(f"{removed} {label} de {terr_name} detruit(s) apres 3 captures.")
        else:
            state.industrial_capture_counts[territory_id] = count
            messages.append(f"Amenagements industriels de {terr_name}: capture {count}/3.")

    if territory_id in state.cultural_center_ages:
        count = state.cultural_capture_counts.get(territory_id, 0) + 1
        if count >= SPECIAL_CAPTURE_LIMIT:
            removed = len(state.cultural_center_ages.get(territory_id, []))
            state.cultural_center_ages.pop(territory_id, None)
            state.cultural_capture_counts.pop(territory_id, None)
            # Le centre ne disparait pas : il devient une ruine, definitive.
            add_ruin(state, territory_id)
            messages.append(
                f"{removed} centre(s) culturel(s) de {terr_name} detruit(s) apres 3 captures : "
                f"il n'en reste qu'une ruine ({RUIN_INCOME} ecu(s) et {RUIN_CULTURE} points de culture par tour)."
            )
        else:
            state.cultural_capture_counts[territory_id] = count
            messages.append(f"Centres culturels de {terr_name}: capture {count}/3.")

    if territory_id in state.university_territory_ids:
        count = state.university_capture_counts.get(territory_id, 0) + 1
        if count >= SPECIAL_CAPTURE_LIMIT:
            remove_university(state, territory_id)
            messages.append(f"Universite de {terr_name} detruite apres 3 captures.")
        else:
            state.university_capture_counts[territory_id] = count
            messages.append(f"Universite de {terr_name}: capture {count}/3.")

    if territory_id in state.temple_territory_ids:
        count = state.temple_capture_counts.get(territory_id, 0) + 1
        if count >= SPECIAL_CAPTURE_LIMIT:
            remove_temple(state, territory_id)
            messages.append(f"Temple de {terr_name} detruit apres 3 captures.")
        else:
            state.temple_capture_counts[territory_id] = count
            messages.append(f"Temple de {terr_name}: capture {count}/3.")
    return messages


# ----------------------------------------------------------------------
# Paradis fiscaux : mutations
# ----------------------------------------------------------------------

def remove_religious_influence_from_tax_haven(state: GameState, territory_id: int) -> None:
    state.religious_influence.pop(territory_id, None)


def add_tax_haven_capital(state: GameState, player: int, territory_id: int) -> None:
    state.last_stand_bonus_players.add(player)
    capital_ids = get_player_tax_haven_capital_ids(state, player)
    capital_ids.add(territory_id)
    state.last_stand_bonus_territory[player] = capital_ids
    remove_religious_influence_from_tax_haven(state, territory_id)


def remove_tax_haven_player(state: GameState, player: int) -> bool:
    if is_commercial_city_player(state, player):
        return False
    if player not in state.last_stand_bonus_players and player not in state.last_stand_bonus_territory:
        return False
    state.last_stand_bonus_players.discard(player)
    state.last_stand_bonus_territory.pop(player, None)
    return True


def remove_tax_haven_capital(state: GameState, player: int, territory_id: int) -> None:
    capital_ids = get_player_tax_haven_capital_ids(state, player)
    capital_ids.discard(territory_id)
    if capital_ids:
        state.last_stand_bonus_players.add(player)
        state.last_stand_bonus_territory[player] = capital_ids
    else:
        remove_tax_haven_player(state, player)


def deactivate_last_stand_bonus_after_conquest(state: GameState, player: int) -> bool:
    """Retire le statut paradis fiscal apres une conquete militaire.

    N'est appelee que lors d'une capture par la force ; les autres
    acquisitions de territoire ne doivent pas la declencher.
    """
    if player < 0 or is_onu_player(state, player) or is_commercial_city_player(state, player):
        return False
    return remove_tax_haven_player(state, player)


def count_player_universities(state: GameState, player: int) -> int:
    return sum(
        1
        for territory_id in state.university_territory_ids
        if 0 <= territory_id < len(state.territories)
        and state.territories[territory_id].owner == player
    )


def get_tax_haven_territory_limit(state: GameState, player: int) -> Optional[int]:
    if is_human_player_id(state, player):
        return None
    return TAX_HAVEN_LOSS_TERRITORY_THRESHOLD


def enforce_last_stand_bonus_limits(state: GameState, begin_of_turn: bool = False) -> Optional[str]:
    """Retire le paradis fiscal uniquement au debut du tour du joueur concerne."""
    if not begin_of_turn:
        return None
    player = state.current_player
    if is_potential_commercial_city_player(state, player):
        refresh_last_stand_bonus_state(state)
        return None
    if player not in state.last_stand_bonus_players:
        return None
    territory_count = state.tax_haven_turn_start_territory_counts.get(
        player,
        count_player_territories(state, player),
    )
    territory_limit = get_tax_haven_territory_limit(state, player)
    if territory_limit is None or territory_count <= territory_limit:
        return None
    remove_tax_haven_player(state, player)
    university_count = count_player_universities(state, player)
    return (
        f"J{player + 1} controle {territory_count} territoires en debut de tour "
        f"avec {university_count} universite(s), au-dessus du plafond PF de {territory_limit} "
        f": paradis fiscal termine."
    )


# ----------------------------------------------------------------------
# Alliances
# ----------------------------------------------------------------------

def is_nation_alliance_active(state: GameState, player_a: int, player_b: int) -> bool:
    return player_a == player_b


def normalize_ai_alliance_key(ai_a: int, ai_b: int) -> Tuple[int, int]:
    return tuple(sorted((ai_a, ai_b)))


def get_commercial_city_wonder_ally(state: GameState) -> Optional[int]:
    ally = get_wonder_controller(state, "golden_pact_palace")
    if ally is None or is_commercial_city_player(state, ally):
        return None
    return ally


def cleanup_expired_alliances(state: GameState) -> None:
    # La branche guerre froide de x45 est morte (mecanique abandonnee).
    if state.active_alliances:
        state.active_alliances = {
            key: expires_turn
            for key, expires_turn in state.active_alliances.items()
            if state.turn < expires_turn
            and is_human_player_id(state, key[0])
            and is_ai_player(state, key[1])
            and any(terr.owner == key[0] for terr in state.territories)
            and any(terr.owner == key[1] for terr in state.territories)
        }
        state.alliance_start_turns = {
            key: start for key, start in state.alliance_start_turns.items()
            if key in state.active_alliances
        }
    if state.active_ai_alliances:
        state.active_ai_alliances = {
            key: expires_turn
            for key, expires_turn in state.active_ai_alliances.items()
            if state.turn < expires_turn
            and all(is_ai_player(state, player) for player in key)
            and all(not is_onu_player(state, player) for player in key)
            and all(any(terr.owner == player for terr in state.territories) for player in key)
        }
        state.ai_alliance_start_turns = {
            key: start_turn
            for key, start_turn in state.ai_alliance_start_turns.items()
            if key in state.active_ai_alliances
        }
    if state.active_offensive_alliances:
        state.active_offensive_alliances = {
            key: (target, expires_turn)
            for key, (target, expires_turn) in state.active_offensive_alliances.items()
            if state.turn < expires_turn
            and is_human_player_id(state, key[0])
            and is_ai_player(state, key[1])
            and any(terr.owner == key[0] for terr in state.territories)
            and any(terr.owner == key[1] for terr in state.territories)
            and any(terr.owner == target for terr in state.territories)
        }
        state.offensive_alliance_start_turns = {
            key: start for key, start in state.offensive_alliance_start_turns.items()
            if key in state.active_offensive_alliances
        }
    enforce_commercial_city_wonder_exclusivity(state)


def is_alliance_active(state: GameState, human_player: int, ai_player: int) -> bool:
    cleanup_expired_alliances(state)
    return state.turn < state.active_alliances.get((human_player, ai_player), -1)


def is_offensive_alliance_active(state: GameState, human_player: int, ai_player: int) -> bool:
    cleanup_expired_alliances(state)
    data = state.active_offensive_alliances.get((human_player, ai_player))
    return data is not None and state.turn < data[1]


def is_ai_alliance_active(state: GameState, ai_a: int, ai_b: int) -> bool:
    if ai_a == ai_b:
        return False
    cleanup_expired_alliances(state)
    key = normalize_ai_alliance_key(ai_a, ai_b)
    return state.turn < state.active_ai_alliances.get(key, -1)


def is_attack_blocked_by_alliance(state: GameState, attacker: int, defender: int) -> bool:
    if attacker != defender and "orvane_oath" in state.wonder_territories:
        # Un serment definitif se tient : le patron et son allie ne
        # s'attaquent pas, dans un sens comme dans l'autre.
        patron = get_eternal_ally_patron(state)
        if patron is not None:
            bloc = get_victory_bloc(state, patron)
            if len(bloc) > 1 and attacker in bloc and defender in bloc:
                return True
    if attacker != defender and "golden_pact_palace" in state.wonder_territories:
        attacker_is_commercial = is_commercial_city_player(state, attacker)
        defender_is_commercial = is_commercial_city_player(state, defender)
        if attacker_is_commercial or defender_is_commercial:
            # Le Palais remplace entierement la diplomatie initiale de la CC,
            # meme quand il n'a plus de controleur valide (territoire passe a
            # l'ONU, fige ou aux mains de la CC) : la CC n'a alors simplement
            # plus d'allie protege et attaque tout le monde.
            ally = get_commercial_city_wonder_ally(state)
            other_player = defender if attacker_is_commercial else attacker
            return ally is not None and other_player == ally
    if attacker != defender and state.final_duel_active:
        champions = set(state.final_duel_champions or ())
        attacker_bloc = state.final_duel_alliances.get(
            attacker, attacker if attacker in champions else None)
        defender_bloc = state.final_duel_alliances.get(
            defender, defender if defender in champions else None)
        if attacker_bloc is not None and attacker_bloc == defender_bloc:
            return True
    # Guerre froide et vassaux : mecaniques abandonnees, blocs morts dans x45.
    if attacker != defender and is_nation_alliance_active(state, attacker, defender):
        if is_human_player_id(state, attacker) and is_ai_player(state, defender):
            return False
        return True
    if attacker != defender and is_commercial_city_player(state, attacker):
        if is_commercial_city_player(state, defender) or is_human_player_id(state, defender):
            return False
    if attacker != defender and is_ai_player(state, attacker) and is_ai_player(state, defender):
        if is_ai_alliance_active(state, attacker, defender):
            return True
        attacker_cc = is_commercial_city_player(state, attacker)
        defender_cc = is_commercial_city_player(state, defender)
        if attacker_cc != defender_cc:
            return True
    if is_ai_player(state, attacker) and is_human_player_id(state, defender):
        return is_alliance_active(state, defender, attacker)
    return False


def break_alliance_due_to_human_attack(state: GameState, attacker: int, defender: int) -> Optional[str]:
    if not is_human_player_id(state, attacker) or not is_ai_player(state, defender):
        return None
    key = (attacker, defender)
    messages = []
    # Alliance nationale : is_nation_alliance_active exige attacker == defender,
    # impossible ici (humain vs IA) ; la branche de x45 est morte.
    if is_alliance_active(state, attacker, defender):
        state.active_alliances.pop(key, None)
        state.alliance_start_turns.pop(key, None)
        messages.append(f"alliance defensive rompue avec J{defender + 1}")
    if is_offensive_alliance_active(state, attacker, defender):
        state.active_offensive_alliances.pop(key, None)
        state.offensive_alliance_start_turns.pop(key, None)
        messages.append(f"alliance offensive rompue avec J{defender + 1}")
    if not messages:
        return None
    message = f"Alliance rompue : J{attacker + 1} attaque J{defender + 1} (" + ", ".join(messages) + ")."
    record_major_event(state, message)
    return message


# ----------------------------------------------------------------------
# Nations
# ----------------------------------------------------------------------

def get_owned_components(state: GameState, player: int) -> List[List[int]]:
    owned_ids = {terr.id for terr in state.territories if terr.owner == player}
    components: List[List[int]] = []
    seen: Set[int] = set()
    for territory_id in sorted(owned_ids):
        if territory_id in seen:
            continue
        stack = [territory_id]
        seen.add(territory_id)
        component: List[int] = []
        while stack:
            current = stack.pop()
            component.append(current)
            for neighbor_id in state.territories[current].neighbors:
                if neighbor_id in owned_ids and neighbor_id not in seen:
                    seen.add(neighbor_id)
                    stack.append(neighbor_id)
        components.append(sorted(component))
    return components


def component_has_all_nation_structures(state: GameState, territory_ids: List[int]) -> bool:
    territory_set = set(territory_ids)
    return (
        bool(state.fortress_territory_ids & territory_set)
        and bool(state.factory_territory_ids & territory_set)
        and bool(state.port_territory_ids & territory_set)
        and bool(state.airport_territory_ids & territory_set)
        and bool(state.temple_territory_ids & territory_set)
        and any(get_cultural_center_count(state, tid) > 0 for tid in territory_set)
        and bool(state.university_territory_ids & territory_set)
    )


def get_active_regular_capital_id_for_player(state: GameState, player: int) -> Optional[int]:
    capital_id = state.player_capital_ids.get(player)
    if capital_id is None or not (0 <= capital_id < len(state.territories)):
        return None
    if state.territories[capital_id].owner != player:
        return None
    if is_onu_player(state, player) or is_potential_commercial_city_player(state, player):
        return None
    return capital_id


def component_has_active_regular_capital(state: GameState, player: int, territory_ids: List[int]) -> bool:
    territory_set = set(territory_ids)
    if is_commercial_city_player(state, player):
        capital_id = get_commercial_city_capital_id(state, player)
        return capital_id is not None and capital_id in territory_set
    capital_id = get_active_regular_capital_id_for_player(state, player)
    return capital_id is not None and capital_id in territory_set


def player_qualifies_for_nation_via_capitol(state: GameState, player: int) -> bool:
    """Capitole d'Aurelia : la capitale posee sur la merveille ouvre a elle
    seule le statut de nation, sans exigence de taille ni de structures.

    Le statut est acquis immediatement (cf.
    ``update_nation_qualification_progress``) : ni delai de conservation, ni
    bloc d'un seul tenant, ni amenagements. Que la capitale ait ete deplacee
    sur la merveille ou la merveille batie sur la capitale ne change rien.
    """
    capitol_id = state.wonder_territories.get("aurelia_capitol")
    if capitol_id is None or not (0 <= capitol_id < len(state.territories)):
        return False
    if state.territories[capitol_id].owner != player:
        return False
    return component_has_active_regular_capital(state, player, [capitol_id])


def find_player_nation_component(
    state: GameState, player: int, require_capital: bool = True,
) -> Optional[List[int]]:
    if player < 0 or is_onu_player(state, player):
        return None
    if player_qualifies_for_nation_via_capitol(state, player):
        capitol_id = state.wonder_territories["aurelia_capitol"]
        for component in get_owned_components(state, player):
            if capitol_id in component:
                return component
    for component in get_owned_components(state, player):
        if len(component) < NATION_MIN_TERRITORIES:
            continue
        if not component_has_all_nation_structures(state, component):
            continue
        if require_capital and not component_has_active_regular_capital(state, player, component):
            continue
        return component
    return None


def reset_nation_qualification_progress(state: GameState, player: int) -> None:
    state.nation_qualification_start_turns.pop(player, None)


def convert_commercial_city_to_nation(state: GameState, player: int) -> Optional[str]:
    if player not in state.commercial_city_players:
        return None
    former_capital_id = get_commercial_city_capital_id(state, player)
    state.commercial_city_players.discard(player)
    state.commercial_city_capital_ids.pop(player, None)
    state.last_stand_bonus_players.discard(player)
    state.last_stand_bonus_territory.pop(player, None)
    if (
        former_capital_id is not None
        and 0 <= former_capital_id < len(state.territories)
        and state.territories[former_capital_id].owner == player
    ):
        state.player_capital_ids[player] = former_capital_id
    assign_ai_personality_to_player(state, player, "standard")
    state.pending_commercial_city_spawns = max(0, state.pending_commercial_city_spawns) + 1
    sanitize_player_capitals(state)
    return (
        f"J{player + 1} perd definitivement son statut de Cite commercante et devient une nation IA standard. "
        "Une nouvelle Cite commercante apparaitra au debut du prochain cycle de tours."
    )


def form_nation_for_player(state: GameState, player: int) -> Optional[str]:
    if player in state.nation_players:
        return None
    component = find_player_nation_component(state, player)
    if component is None:
        return None
    cc_note = convert_commercial_city_to_nation(state, player)
    state.nation_players.add(player)
    reset_nation_qualification_progress(state, player)
    state.nation_capital_loss_start_turns.pop(player, None)
    message = (
        f"Tour {state.turn}: J{player + 1} devient une nation "
        f"({len(component)} territoires contigus avec tous les amenagements requis). "
        f"Ses revenus sont desormais divises par {NATION_INCOME_DIVISOR}."
    )
    if cc_note:
        message += " " + cc_note
    record_major_event(state, message)
    return message


def update_nation_qualification_progress(state: GameState, player: int) -> Optional[str]:
    if player in state.nation_players:
        reset_nation_qualification_progress(state, player)
        return None
    component = find_player_nation_component(state, player)
    if component is None:
        reset_nation_qualification_progress(state, player)
        return None
    if player_qualifies_for_nation_via_capitol(state, player):
        # Capitole d'Aurelia : le statut de nation est acquis des que la
        # capitale est posee sur la merveille (ou la merveille sur la
        # capitale), sans delai de conservation ni aucune autre condition.
        return form_nation_for_player(state, player)
    if player not in state.nation_qualification_start_turns:
        state.nation_qualification_start_turns[player] = state.turn
        return (
            f"Tour {state.turn}: J{player + 1} remplit les criteres nationaux. "
            f"Il devra les conserver pendant {NATION_QUALIFICATION_DELAY_TURNS} tours."
        )
    if state.turn - state.nation_qualification_start_turns[player] < NATION_QUALIFICATION_DELAY_TURNS:
        return None
    return form_nation_for_player(state, player)


def lose_nation_status_if_needed(state: GameState, player: int) -> Optional[str]:
    if player not in state.nation_players:
        state.nation_capital_loss_start_turns.pop(player, None)
        return None

    territory_count = count_player_territories(state, player)
    loss_reason: Optional[str] = None
    if territory_count <= 1:
        loss_reason = "il ne controle plus qu'un territoire"
    else:
        capital_id = get_active_regular_capital_id_for_player(state, player)
        if capital_id is not None:
            state.nation_capital_loss_start_turns.pop(player, None)
            return None
        if player not in state.nation_capital_loss_start_turns:
            state.nation_capital_loss_start_turns[player] = state.turn
            return (
                f"Tour {state.turn}: J{player + 1} n'a plus de capitale. "
                f"Le statut de nation sera perdu si la situation dure {NATION_CAPITAL_LOSS_DELAY_TURNS} tours."
            )
        if state.turn - state.nation_capital_loss_start_turns[player] < NATION_CAPITAL_LOSS_DELAY_TURNS:
            return None
        loss_reason = "il est reste dix tours sans capitale"

    state.nation_players.discard(player)
    reset_nation_qualification_progress(state, player)
    state.nation_capital_loss_start_turns.pop(player, None)
    territory = next((terr for terr in state.territories if terr.owner == player), None)
    if territory is not None and territory_count <= 1:
        add_tax_haven_capital(state, player, territory.id)
        if territory.id not in state.fortress_territory_ids:
            state.fortress_territory_ids.add(territory.id)
            state.fortress_capture_counts[territory.id] = 0
        message = f"Tour {state.turn}: J{player + 1} perd son statut de nation ({loss_reason}) et bascule en paradis fiscal sur {territory.name}."
    else:
        message = f"Tour {state.turn}: J{player + 1} perd son statut de nation ({loss_reason})."
    record_major_event(state, message)
    return message


def sanitize_nation_diplomacy(state: GameState) -> None:
    active_players = set(get_active_players(state))
    state.nation_players = {
        player for player in state.nation_players
        if player in active_players
    }
    state.nation_qualification_start_turns = {
        player: start_turn
        for player, start_turn in state.nation_qualification_start_turns.items()
        if player in active_players and player not in state.nation_players
    }
    state.nation_capital_loss_start_turns = {
        player: start_turn
        for player, start_turn in state.nation_capital_loss_start_turns.items()
        if player in state.nation_players
    }
    # nation_alliances / nation_wars / guerre froide : mecaniques abandonnees,
    # x45 les remet a vide ; GameState ne les stocke pas.


def refresh_nation_states(state: GameState, trigger_player: Optional[int] = None) -> List[str]:
    if state.final_duel_active:
        state.nation_players = set()
        state.nation_qualification_start_turns = {}
        state.nation_capital_loss_start_turns = {}
        return []
    messages: List[str] = []
    active_players = get_active_players(state)
    for player in list(state.nation_players):
        message = lose_nation_status_if_needed(state, player)
        if message:
            messages.append(message)
    for player in active_players:
        message = update_nation_qualification_progress(state, player)
        if message:
            messages.append(message)
    sanitize_nation_diplomacy(state)
    return messages


# ----------------------------------------------------------------------
# Territoires soumis (protectorats ONU)
# ----------------------------------------------------------------------

def is_sanctuary_territory(state: GameState, territory_id: int) -> bool:
    return territory_id in state.sanctuary_territory_ids


def is_submitted_territory(state: GameState, territory_id: int) -> bool:
    return territory_id in state.submitted_territory_ids


def should_force_submit_for_nation_limit(state: GameState, attacker: int) -> bool:
    return False


def get_nation_territory_limit(state: GameState, player: int) -> int:
    return 10 ** 9


def should_submit_conquered_territory(
    state: GameState,
    attacker: int,
    territory: Territory,
    defeated_regiments: int = 1,
    rng=random,
    submit_decider=None,
) -> bool:
    """Decide si un territoire conquis par une nation est soumis a l'ONU.

    Pour une IA, la regle est aleatoire (1 chance sur
    ``AI_NATION_SUBMISSION_DENOMINATOR``). Pour un humain, la decision est
    deleguee a ``submit_decider(attacker, territory, defeated_regiments)`` :
    boite de dialogue dans x45, question au client dans la version web.
    Sans decideur, l'annexion normale s'applique (comme x45 sans Tkinter).
    """
    if state.final_duel_active:
        return False
    if attacker not in state.nation_players:
        return False
    if is_sanctuary_territory(state, territory.id) or territory.owner == state.onu_player_id:
        return False
    if is_ai_player(state, attacker):
        return rng.randint(1, AI_NATION_SUBMISSION_DENOMINATOR) == 1
    if submit_decider is not None:
        return bool(submit_decider(attacker, territory, defeated_regiments))
    return False


def submit_conquered_territory(state: GameState, territory_id: int, overlord: int, regiments: int) -> bool:
    if state.final_duel_active:
        return False
    if overlord not in state.nation_players:
        return False
    if not (0 <= territory_id < len(state.territories)):
        return False
    terr = state.territories[territory_id]
    terr.owner = state.onu_player_id
    terr.regiments = max(1, int(regiments))
    terr.reinforcement_bonus = 1
    state.sanctuary_territory_ids.add(territory_id)
    state.submitted_territory_ids.add(territory_id)
    state.submitted_territory_overlords[territory_id] = overlord
    state.submitted_territory_created_turns[territory_id] = state.turn
    state.ultra_super_territory_ids.discard(territory_id)
    state.super_territory_ids.discard(territory_id)
    return True


# ----------------------------------------------------------------------
# Eliminations
# ----------------------------------------------------------------------

def mark_eliminated_player_if_human(state: GameState, player: int) -> None:
    if is_human_player_id(state, player):
        state.eliminated_human_players.add(player)


def refresh_eliminated_human_players(state: GameState) -> None:
    state.eliminated_human_players = {
        player for player in state.eliminated_human_players
        if 0 <= player < state.num_players
        and is_human_player_id(state, player)
        and not any(terr.owner == player for terr in state.territories)
    }


def transfer_eliminated_player_money(state: GameState, eliminated_player: int, winner: int) -> str:
    if eliminated_player < 0 or winner < 0 or eliminated_player == winner:
        return ""
    ensure_player_economy(state, eliminated_player)
    ensure_player_economy(state, winner)
    amount = state.player_money.get(eliminated_player, 0)
    if amount <= 0:
        return ""
    state.player_money[winner] += amount
    state.player_money[eliminated_player] = 0
    return f" J{winner + 1} recupere {amount} ecu(s) de J{eliminated_player + 1}."


# ----------------------------------------------------------------------
# Evenements punitifs (annexion de sanctuaire, chaos)
# ----------------------------------------------------------------------

def is_protected_from_revolt(state: GameState, territory_id: int) -> bool:
    """Ce territoire est-il a l'abri d'une revolte ou d'une trahison ?

    Version simplifiee uniquement : une forteresse ne change jamais de camp
    sans combat. Il faut venir la prendre.
    """
    return is_simple_mode(state) and territory_id in state.fortress_territory_ids


def is_protected_from_revolt_by_national_religion(state: GameState, territory_id: int) -> bool:
    """Ce territoire est-il tenu par la foi de son proprietaire ?

    Avantage des religions nationales : un territoire sous l'influence de la
    religion nationale fondee par celui qui le possede ne se revolte jamais.
    Ni revolte, ni revolution, ni trahison, ni sedition. La religion de la
    merveille (Elyrion) ne protege pas.
    """
    if not (0 <= territory_id < len(state.territories)):
        return False
    religion_id = get_player_national_religion_id(state, state.territories[territory_id].owner)
    if religion_id is None:
        return False
    return state.religious_influence.get(territory_id) == religion_id


def choose_owned_contiguous_block(
    state: GameState, player: int, count: int, rng=random,
    exclude_fortresses: bool = False,
    exclude_religion_protected: bool = False,
) -> List[Territory]:
    """Choisit si possible un bloc contigu de territoires appartenant au joueur.

    Les capitales ordinaires actives sont exclues du tirage.
    ``exclude_fortresses`` ecarte en plus les territoires fortifies : les
    appelants le passent pour les revoltes et les trahisons, ou la version
    simplifiee protege les forteresses (``is_protected_from_revolt``).
    ``exclude_religion_protected`` ecarte les territoires acquis a la religion
    nationale de leur proprietaire : revoltes, revolutions et trahisons le
    passent, le chaos mondial non.
    """
    # Regle dictee : en paradis fiscal, aucun evenement ne prend un
    # territoire. Revolte, trahison, revolution, chaos, sanction ONU :
    # tous passent par ici, aucun ne trouve de cible.
    if is_tax_haven_protected_player(state, player):
        return []
    owned_ids = [
        terr.id for terr in state.territories
        if terr.owner == player and not is_active_regular_capital(state, terr.id)
        and not (exclude_fortresses and is_protected_from_revolt(state, terr.id))
        and not (
            exclude_religion_protected
            and is_protected_from_revolt_by_national_religion(state, terr.id)
        )
    ]
    if count <= 0 or not owned_ids:
        return []
    target_count = min(count, len(owned_ids))
    # Regle dictee : un evenement ne raye jamais un joueur de la carte. Il
    # lui reste toujours un territoire, meme sans capitale a proteger.
    total_owned = count_player_territories_fast(state, player)
    target_count = min(target_count, max(0, total_owned - 1))
    if target_count <= 0:
        return []
    owned_set = set(owned_ids)

    components: List[List[int]] = []
    seen: Set[int] = set()
    for tid in owned_ids:
        if tid in seen:
            continue
        stack = [tid]
        seen.add(tid)
        component: List[int] = []
        while stack:
            current = stack.pop()
            component.append(current)
            for neighbor_id in state.territories[current].neighbors:
                if neighbor_id in owned_set and neighbor_id not in seen:
                    seen.add(neighbor_id)
                    stack.append(neighbor_id)
        components.append(component)

    eligible_components = [component for component in components if len(component) >= target_count]
    if eligible_components:
        component = rng.choice(eligible_components)
        start_id = rng.choice(component)
        selected: List[int] = [start_id]
        selected_set = {start_id}
        frontier = [nid for nid in state.territories[start_id].neighbors if nid in component]
        rng.shuffle(frontier)
        while frontier and len(selected) < target_count:
            picked = frontier.pop(0)
            if picked in selected_set:
                continue
            selected.append(picked)
            selected_set.add(picked)
            next_neighbors = [
                nid for nid in state.territories[picked].neighbors
                if nid in component and nid not in selected_set and nid not in frontier
            ]
            rng.shuffle(next_neighbors)
            frontier.extend(next_neighbors)
        if len(selected) < target_count:
            remaining = [tid for tid in component if tid not in selected_set]
            rng.shuffle(remaining)
            selected.extend(remaining[: target_count - len(selected)])
        return [state.territories[tid] for tid in selected[:target_count]]

    largest_component = max(components, key=len, default=[])
    selected_ids = list(largest_component)
    remaining_ids = [tid for tid in owned_ids if tid not in selected_ids]
    rng.shuffle(remaining_ids)
    selected_ids.extend(remaining_ids[: target_count - len(selected_ids)])
    return [state.territories[tid] for tid in selected_ids[:target_count]]


def allocate_rebel_player(state: GameState, rng=random) -> Tuple[int, bool]:
    """Cree toujours un nouveau joueur IA pour revolte, revolution ou chaos."""
    new_player = state.num_players
    state.num_players += 1
    state.base_ai_players.add(new_player)
    state.human_controlled_players.discard(new_player)
    state.auto_controlled_players.discard(new_player)
    assign_ai_personality_to_player(state, new_player, None, rng)
    ensure_player_economy(state, new_player)
    bind_eternal_ally_if_possible(state, new_player)
    return new_player, False


def build_global_chaos_event_message(state: GameState, rng=random, prefix: Optional[str] = None) -> Optional[str]:
    active_players = [
        player for player in get_active_players(state)
        if player not in state.nation_players
    ]
    if not active_players:
        return None

    original_owned = {
        player: [terr for terr in state.territories if terr.owner == player]
        for player in active_players
    }
    territory_changes: List[Tuple[Territory, int, Optional[int]]] = []
    summary_parts: List[str] = []

    for player in active_players:
        owned = original_owned[player]
        lost_count = len(owned) // 3
        if lost_count <= 0:
            continue
        territories_to_lose = choose_owned_contiguous_block(state, player, lost_count, rng)
        if not territories_to_lose:
            continue
        lost_count = len(territories_to_lose)
        summary_parts.append(f"J{player + 1} perd {lost_count}")
        for terr in territories_to_lose:
            receiver: Optional[int]
            if rng.random() < 0.5:
                receiver = None
            else:
                eligible_receivers = [p for p in active_players if p != player]
                receiver = rng.choice(eligible_receivers) if eligible_receivers else None
            territory_changes.append((terr, player, receiver))

    if not territory_changes:
        return None

    independent_groups: dict[int, List[Territory]] = {}
    transferred_count = 0
    for terr, previous_owner, receiver in territory_changes:
        if receiver is None:
            independent_groups.setdefault(previous_owner, []).append(terr)
        else:
            terr.owner = receiver
            transferred_count += 1

    independent_count = 0
    returning_players: List[int] = []
    new_ai_players: List[int] = []
    for previous_owner, territories in independent_groups.items():
        rebel_player, returning_human = allocate_rebel_player(state, rng)
        if returning_human:
            returning_players.append(rebel_player)
        else:
            new_ai_players.append(rebel_player)
        for terr in territories:
            terr.owner = rebel_player
        independent_count += len(territories)

    refresh_eliminated_human_players(state)
    state.turn_phase = "attack"
    detail = ", ".join(summary_parts[:5])
    if len(summary_parts) > 5:
        detail += ", ..."
    comeback_text = ""
    if returning_players:
        comeback_text = " Retour humain: " + ", ".join(f"J{player + 1}" for player in returning_players) + "."
    elif new_ai_players:
        comeback_text = " Nouveau(x) joueur(s) IA: " + ", ".join(f"J{player + 1}" for player in new_ai_players) + "."

    event_prefix = prefix if prefix is not None else f"Tour {state.turn}: episode de chaos."
    return (
        f"{event_prefix} {detail}. "
        f"{independent_count} territoire(s) independant(s), {transferred_count} transfere(s) a d'autres joueurs."
        + comeback_text
    )


def trigger_sanctuary_annexation_event(state: GameState, human_player: int, rng=random) -> str:
    """Sanction appliquee quand un humain annexe un territoire ONU."""
    owned = [terr for terr in state.territories if terr.owner == human_player]
    if len(owned) < 2:
        return "ONU annexee par un humain : sanction impossible, empire trop petit."
    # Regle dictee : un paradis fiscal ne perd pas de territoire hors de la
    # guerre, meme pour avoir annexe un sanctuaire.
    if is_tax_haven_protected_player(state, human_player):
        return (
            f"Sanctuaire ONU annexe : J{human_player + 1} est en paradis fiscal, "
            "aucune sanction ne lui prend de territoire."
        )

    event_type = rng.choice(["revolt_new", "revolt_transfer", "chaos"])

    if event_type == "chaos":
        message = build_global_chaos_event_message(
            state, rng,
            f"Sanctuaire ONU annexe par J{human_player + 1}: chaos mondial.",
        )
        if message is not None:
            return message
        return "Sanctuaire ONU annexe : chaos mondial impossible, trop peu de territoires a bouleverser."

    default_lost_count = min(5, len(owned))
    lost_count = calculate_cultural_revolt_or_betrayal_loss_count(state, human_player, default_lost_count)
    if lost_count <= 0:
        return f"Sanctuaire ONU annexe : sanction de revolte/trahison sans perte pour J{human_player + 1}{get_culture_protection_suffix(state, human_player)}."
    # La sanction est une revolte ou une trahison : en version simplifiee, les
    # forteresses y echappent comme aux evenements d'empire.
    territories_to_transfer = choose_owned_contiguous_block(
        state, human_player, lost_count, rng, exclude_fortresses=True,
        exclude_religion_protected=True,
    )
    if not territories_to_transfer:
        hors = "hors capitale et forteresse" if is_simple_mode(state) else "hors capitale"
        return f"Sanctuaire ONU annexe : sanction de revolte/trahison impossible, aucune cible valide {hors} pour J{human_player + 1}."
    lost_count = len(territories_to_transfer)

    if event_type == "revolt_transfer":
        active_players = [
            player for player in get_active_players(state)
            if player != human_player and not is_commercial_city_player(state, player)
        ]
        if active_players:
            territory_counts = {
                player: sum(1 for terr in state.territories if terr.owner == player)
                for player in active_players
            }
            min_count = min(territory_counts.values())
            receivers = [player for player, count in territory_counts.items() if count == min_count]
            beneficiary_player = rng.choice(receivers)
            for terr in territories_to_transfer:
                terr.owner = beneficiary_player
            refresh_eliminated_human_players(state)
            return f"Sanctuaire ONU annexe : trahison punitive. {lost_count} territoire(s) de J{human_player + 1} passent a J{beneficiary_player + 1}."

    new_player, returning_human = allocate_rebel_player(state, rng)
    for terr in territories_to_transfer:
        terr.owner = new_player
    refresh_eliminated_human_players(state)
    comeback = "nouveau joueur IA"
    return f"Sanctuaire ONU annexe : revolte punitive. {lost_count} territoire(s) de J{human_player + 1} passent a J{new_player + 1} ({comeback})."


# ----------------------------------------------------------------------
# Combat
# ----------------------------------------------------------------------

@dataclass
class AttackResult:
    """Resultat d'une passe de combat (retour x45 enrichi des messages).

    x45 stockait les messages dans des attributs d'instance
    (``last_special_conquest_message``, ``last_alliance_break_message``) et
    affichait l'elimination immediatement ; ici tout est renvoye a l'appelant.
    """

    att_text: str
    def_text: str
    conquered: bool
    special_conquest_message: str = ""
    alliance_break_message: str = ""
    elimination_message: Optional[str] = None


def can_attack_specific_target(
    state: GameState, src: Territory, dst: Territory, ignore_adjacency: bool = False,
) -> bool:
    """``ignore_adjacency=True`` : continuation d'un debarquement maritime
    (la cible n'est pas voisine, la flotte combat depuis la mer)."""
    if is_colonized_player(state, state.current_player):
        return False
    if src.owner != state.current_player or dst.owner == state.current_player or src.regiments < 2:
        return False
    if not ignore_adjacency and dst.id not in src.neighbors:
        return False
    if is_ai_player(state, src.owner) and is_territory_protected_from_ai_attacks(state, dst.id):
        return False
    if is_human_player_id(state, src.owner) and is_territory_protected_from_human_attacks(state, dst.id):
        return False
    if is_attack_blocked_by_alliance(state, src.owner, dst.owner):
        return False
    return True


def resolve_attack_once(
    state: GameState,
    src: Territory,
    dst: Territory,
    rng=random,
    submit_decider=None,
    max_attack_dice: Optional[int] = None,
) -> AttackResult:
    """Resout une passe d'attaque de ``src`` sur ``dst`` (miroir x45).

    ``submit_decider`` est transmis a ``should_submit_conquered_territory``
    pour les nations humaines. ``max_attack_dice`` plafonne les des de
    l'attaquant (handicap de debarquement des expeditions maritimes).
    """
    if is_ai_player(state, src.owner) and is_territory_protected_from_ai_attacks(state, dst.id):
        return AttackResult("attaque interdite", "territoire protege par le Rempart d'Ivoire", False)
    if is_human_player_id(state, src.owner) and is_territory_protected_from_human_attacks(state, dst.id):
        return AttackResult("attaque interdite", "territoire protege par le Rempart d'Obsidienne", False)
    alliance_break_message = break_alliance_due_to_human_attack(state, src.owner, dst.owner) or ""
    if src.regiments >= 5 and can_player_attack_with_four_dice(state, src.owner):
        att_dice = 4
    else:
        att_dice = 1 if src.regiments == 2 else 2 if src.regiments == 3 else 3
    if max_attack_dice is not None:
        att_dice = min(att_dice, max_attack_dice)
    if dst.id in state.fortress_territory_ids and dst.regiments >= 3:
        def_dice = 3
    else:
        def_dice = 1 if dst.regiments == 1 else min(2, dst.regiments)

    att_rolls = sorted([rng.randint(1, 6) for _ in range(att_dice)], reverse=True)
    def_rolls = sorted([rng.randint(1, 6) for _ in range(def_dice)], reverse=True)

    comparisons = min(len(att_rolls), len(def_rolls))
    att_losses = 0
    def_losses = 0
    for i in range(comparisons):
        if att_rolls[i] > def_rolls[i]:
            def_losses += 1
        else:
            att_losses += 1

    defender_regiments_before_loss = dst.regiments
    src.regiments = max(1, src.regiments - att_losses)
    dst.regiments = max(0, dst.regiments - def_losses)

    if dst.regiments <= 0:
        previous_owner = dst.owner
        was_sanctuary = is_sanctuary_territory(state, dst.id)
        was_submitted = is_submitted_territory(state, dst.id)
        attacker = src.owner
        submitted_regiments = max(1, min(def_losses, defender_regiments_before_loss))
        submit_instead_of_annex = (
            not was_sanctuary
            and not was_submitted
            and should_submit_conquered_territory(
                state, attacker, dst, submitted_regiments, rng, submit_decider,
            )
        )
        dst.owner = attacker
        moved = src.regiments - 1 if src.regiments > 1 else 0
        if submit_instead_of_annex:
            dst.regiments = submitted_regiments
        else:
            src.regiments -= moved
            dst.regiments = moved

        culture_preserves_last_stand = (
            not submit_instead_of_annex
            and attacker in state.last_stand_bonus_players
            and has_culture_advantage(state, attacker, previous_owner)
        )
        # Une soumission n'est pas une annexion : le territoire bascule en
        # protectorat ONU et ne doit jamais faire perdre le statut de paradis
        # fiscal a l'attaquant.
        lost_last_stand_bonus = (
            False
            if submit_instead_of_annex or culture_preserves_last_stand
            else deactivate_last_stand_bonus_after_conquest(state, attacker)
        )
        special_capture_messages = register_special_capture(state, dst.id) if not submit_instead_of_annex else []
        original_capital_owner = get_regular_capital_owner(state, dst.id)
        if original_capital_owner is not None:
            if original_capital_owner == attacker:
                special_capture_messages.insert(0, f"{dst.name} redevient la capitale de J{attacker + 1}: revenu x10 restaure.")
            else:
                special_capture_messages.insert(0, f"{dst.name} est capturee : elle perd son statut de capitale de J{original_capital_owner + 1}.")

        if submit_instead_of_annex:
            forced_by_limit = should_force_submit_for_nation_limit(state, attacker)
            submit_conquered_territory(state, dst.id, attacker, submitted_regiments)
            if forced_by_limit:
                special_capture_messages.insert(0, f"{dst.name} est automatiquement soumis par J{attacker + 1}: limite nationale atteinte ({get_nation_territory_limit(state, attacker)} territoires controles).")
            else:
                special_capture_messages.insert(0, f"{dst.name} est soumis par J{attacker + 1}: tribut actif, garnison locale maintenue a {submitted_regiments} regiment(s).")

        if culture_preserves_last_stand:
            special_capture_messages.insert(0, f"J{attacker + 1} conserve son paradis fiscal grace a son avantage culturel.")
        elif lost_last_stand_bonus:
            special_capture_messages.insert(0, f"J{attacker + 1} perd son avantage financier de dernier bastion.")

        if was_sanctuary:
            state.sanctuary_territory_ids.discard(dst.id)
            state.submitted_territory_ids.discard(dst.id)
            state.submitted_territory_overlords.pop(dst.id, None)
            state.submitted_territory_created_turns.pop(dst.id, None)
            if is_human_player_id(state, attacker):
                special_conquest_message = trigger_sanctuary_annexation_event(state, attacker, rng)
            else:
                special_conquest_message = f"Ordinateur J{attacker + 1}: annexion d'un sanctuaire ONU. Aucun effet special."
            if special_capture_messages:
                special_conquest_message += " " + " ".join(special_capture_messages)
            nation_notes = refresh_nation_states(state, trigger_player=attacker)
            if nation_notes:
                special_conquest_message += " " + " ".join(nation_notes)
            record_replay_snapshot(
                state,
                f"Tour {state.turn} - J{attacker + 1} annexe le sanctuaire {dst.name}",
            )
            return AttackResult(
                f"{att_rolls}", f"{def_rolls}", True,
                special_conquest_message, alliance_break_message,
            )

        special_conquest_message = " ".join(special_capture_messages) if special_capture_messages else ""

        enforce_last_stand_bonus_limits(state)

        elimination_message: Optional[str] = None
        if previous_owner >= 0 and not any(t.owner == previous_owner for t in state.territories):
            if (
                state.final_duel_active
                and previous_owner in set(state.final_duel_champions or ())
            ):
                attacker_bloc = state.final_duel_alliances.get(
                    attacker,
                    attacker if attacker in set(state.final_duel_champions or ()) else None,
                )
                if attacker_bloc is not None and attacker_bloc != previous_owner:
                    state.final_duel_pending_winner = attacker_bloc
            mark_eliminated_player_if_human(state, previous_owner)
            refresh_eliminated_human_players(state)
            winner = attacker
            owned = [t for t in state.territories if t.owner == winner]
            for _ in range(5):
                if not owned:
                    break
                terr = rng.choice(owned)
                terr.regiments += 1
            money_note = transfer_eliminated_player_money(state, previous_owner, winner)
            elimination_message = (
                f"Le joueur {previous_owner + 1} est elimine ! "
                f"Le joueur {winner + 1} recoit 5 regiments de bonus." + money_note
            )
        nation_notes = refresh_nation_states(state, trigger_player=attacker)
        if nation_notes:
            if special_conquest_message:
                special_conquest_message += " " + " ".join(nation_notes)
            else:
                special_conquest_message = " ".join(nation_notes)
        action = "soumet" if submit_instead_of_annex else "conquiert"
        record_replay_snapshot(
            state,
            f"Tour {state.turn} - J{attacker + 1} {action} {dst.name}",
        )
        return AttackResult(
            f"{att_rolls}", f"{def_rolls}", True,
            special_conquest_message, alliance_break_message, elimination_message,
        )

    return AttackResult(f"{att_rolls}", f"{def_rolls}", False, "", alliance_break_message)


# ----------------------------------------------------------------------
# Science du tour
# ----------------------------------------------------------------------

def get_university_science_output(state: GameState, territory_id: int) -> int:
    age = max(0, int(state.university_ages.get(territory_id, 0)))
    if age >= 100:
        return 10
    if age >= 40:
        return 4
    if age >= 10:
        return 2
    return 1


def calculate_territory_science(state: GameState, territory: Territory) -> int:
    if territory.owner == state.onu_player_id or territory.id not in state.university_territory_ids:
        return 0
    return get_university_science_output(state, territory.id)


def calculate_player_science_income(state: GameState, player: int) -> int:
    if player < 0 or is_onu_player(state, player):
        return 0
    science = sum(
        calculate_territory_science(state, terr)
        for terr in state.territories if terr.owner == player
    )
    if is_apocalypse_active(state):
        science //= APOCALYPSE_DIVISOR
    return science


def get_base_player_science(state: GameState, player: int) -> int:
    if player < 0 or is_onu_player(state, player):
        return 0
    state.player_science.setdefault(player, 0)
    return state.player_science.get(player, 0)


def add_science_for_player(state: GameState, player: int) -> int:
    science_income = calculate_player_science_income(state, player)
    if science_income > 0:
        state.player_science[player] = get_base_player_science(state, player) + science_income
    else:
        state.player_science.setdefault(player, get_base_player_science(state, player))
    return science_income


def age_cultural_centers_one_turn(state: GameState) -> None:
    for tid in list(state.cultural_center_ages):
        state.cultural_center_ages[tid] = [age + 1 for age in state.cultural_center_ages.get(tid, [])]


def age_universities_one_turn(state: GameState) -> None:
    for tid in list(state.university_ages):
        if tid in state.university_territory_ids:
            state.university_ages[tid] = max(0, int(state.university_ages.get(tid, 0))) + 1
        else:
            state.university_ages.pop(tid, None)


# ----------------------------------------------------------------------
# Religion : fondation et expansion
# ----------------------------------------------------------------------

def get_religion_name(state: GameState, religion_id: int) -> str:
    if 0 <= religion_id < len(RELIGIONS):
        return str(RELIGIONS[religion_id]["name"])
    return "Religion inconnue"


def get_religion_symbol(state: GameState, religion_id: int) -> str:
    if 0 <= religion_id < len(RELIGIONS):
        return str(RELIGIONS[religion_id]["symbol"])
    return "?"


def is_wonder_religion(religion_id: Optional[int]) -> bool:
    """Elyrion et Solmyre : les religions nees d'une merveille."""
    return religion_id in WONDER_RELIGION_IDS


def get_founded_wonder_religion_ids(state: GameState) -> List[int]:
    """Les religions conquerantes dont la merveille fondatrice existe."""
    return [
        religion_id for religion_id, wonder_type in sorted(WONDER_RELIGION_SOURCES.items())
        if wonder_type in state.wonder_territories
    ]


def get_wonder_religion_id_for_wonder(wonder_type: Optional[str]) -> Optional[int]:
    for religion_id, source in WONDER_RELIGION_SOURCES.items():
        if source == wonder_type:
            return religion_id
    return None


def get_religion_founder(state: GameState, religion_id: int) -> Optional[int]:
    if is_wonder_religion(religion_id):
        return get_wonder_controller(state, WONDER_RELIGION_SOURCES[religion_id])
    for player, founded_religion_id in state.religion_founders.items():
        if founded_religion_id == religion_id:
            return player
    return None


def get_religion_spread_interval(state: GameState, religion_id: int) -> Optional[int]:
    founder = get_religion_founder(state, religion_id)
    if founder is None:
        return None
    temple_count = get_player_temple_count(state, founder)
    if temple_count <= 0:
        return None
    capped_count = min(7, temple_count)
    return RELIGION_SPREAD_INTERVAL_BY_TEMPLE_COUNT[capped_count]


def can_religion_replace(state: GameState, religion_id: int, territory_id: int) -> bool:
    """Cette religion peut-elle s'imposer sur un territoire deja acquis ?

    Une religion nationale ne recouvre jamais rien. Une religion conquerante
    recouvre tout, sauf l'autre religion conquerante : Elyrion et Solmyre
    sont l'unique rempart l'une contre l'autre.
    """
    if not is_wonder_religion(religion_id):
        return False
    installed = state.religious_influence.get(territory_id)
    if installed is None or installed == religion_id:
        return False
    return not is_wonder_religion(installed)


def apply_initial_religious_influence(state: GameState, religion_id: int, holy_site_id: int) -> None:
    candidates = [holy_site_id]
    if 0 <= holy_site_id < len(state.territories):
        candidates.extend(state.territories[holy_site_id].neighbors)
    for tid in candidates:
        if not (0 <= tid < len(state.territories)):
            continue
        if is_territory_tax_haven_immune_to_religion(state, tid):
            continue
        if (
            tid != holy_site_id
            and tid in state.religious_influence
            and not can_religion_replace(state, religion_id, tid)
        ):
            continue
        state.religious_influence[tid] = religion_id


def found_religion_if_possible(state: GameState, player: int, territory_id: int) -> Optional[str]:
    sanitize_religion_state(state)
    if player in state.religion_founders:
        return None
    used_religions = set(state.religion_founders.values())
    available = [religion_id for religion_id in range(WONDER_RELIGION_ID) if religion_id not in used_religions]
    if not available:
        return None
    religion_id = available[0]
    state.religion_founders[player] = religion_id
    state.religion_foundation_turns[religion_id] = state.turn
    state.religion_last_spread_turns[religion_id] = state.turn
    state.religion_holy_sites[religion_id] = territory_id
    apply_initial_religious_influence(state, religion_id, territory_id)
    name = get_religion_name(state, religion_id)
    symbol = get_religion_symbol(state, religion_id)
    return f"J{player + 1} fonde la religion {name} ({symbol}) sur {state.territories[territory_id].name}."


def expand_religious_influences_if_due(state: GameState) -> List[str]:
    sanitize_religion_state(state)
    messages: List[str] = []
    for religion_id in sorted(state.religion_foundation_turns):
        founder = get_religion_founder(state, religion_id)
        if founder is None:
            continue
        temple_count = get_player_temple_count(state, founder)
        interval = get_religion_spread_interval(state, religion_id)
        if interval is None:
            # Sans temple, l'expansion est completement arretee et son compteur
            # ne continue pas a accumuler des tours en attente.
            state.religion_last_spread_turns[religion_id] = state.turn
            continue
        founded_turn = state.religion_foundation_turns.get(religion_id, state.turn)
        last_spread_turn = state.religion_last_spread_turns.get(religion_id, founded_turn)
        if state.turn - last_spread_turn < interval:
            continue
        current_ids = [tid for tid, rid in state.religious_influence.items() if rid == religion_id]
        expansion_ids: Set[int] = set()
        for tid in current_ids:
            if not (0 <= tid < len(state.territories)):
                continue
            for neighbor_id in state.territories[tid].neighbors:
                if not (0 <= neighbor_id < len(state.territories)):
                    continue
                if is_territory_tax_haven_immune_to_religion(state, neighbor_id):
                    continue
                if (
                    neighbor_id not in state.religious_influence
                    or can_religion_replace(state, religion_id, neighbor_id)
                ):
                    expansion_ids.add(neighbor_id)
        for tid in sorted(expansion_ids):
            if tid not in state.religious_influence or can_religion_replace(state, religion_id, tid):
                state.religious_influence[tid] = religion_id
        state.religion_last_spread_turns[religion_id] = state.turn
        if expansion_ids:
            messages.append(
                f"{get_religion_name(state, religion_id)} etend son influence sur "
                f"{len(expansion_ids)} territoire(s) avec {temple_count} temple(s) "
                f"(rythme: tous les {interval} tour(s))."
            )
    return messages


# ----------------------------------------------------------------------
# Constructions (batiments et merveilles)
# ----------------------------------------------------------------------

def has_temple(state: GameState, territory_id: int) -> bool:
    return territory_id in state.temple_territory_ids


def has_university(state: GameState, territory_id: int) -> bool:
    return territory_id in state.university_territory_ids


def add_industrial_structure(state: GameState, territory_id: int, structure_type: str) -> bool:
    structure_sets = {
        "factory": state.factory_territory_ids,
        "airport": state.airport_territory_ids,
        "port": state.port_territory_ids,
    }
    target_set = structure_sets.get(structure_type)
    if target_set is None or not (0 <= territory_id < len(state.territories)):
        return False
    if territory_id in target_set:
        return False
    if get_industrial_structure_count(state, territory_id) > 0:
        return False
    target_set.add(territory_id)
    state.industrial_capture_counts.setdefault(territory_id, 0)
    _sync_legacy_industry_aliases(state)
    return True


def can_add_university(state: GameState, territory_id: int) -> bool:
    return 0 <= territory_id < len(state.territories) and territory_id not in state.university_territory_ids


def add_university(state: GameState, territory_id: int) -> bool:
    if not can_add_university(state, territory_id):
        return False
    state.university_territory_ids.add(territory_id)
    state.university_capture_counts.setdefault(territory_id, 0)
    state.university_ages.setdefault(territory_id, 0)
    return True


def can_add_temple(state: GameState, territory_id: int) -> bool:
    return 0 <= territory_id < len(state.territories) and territory_id not in state.temple_territory_ids


def add_temple(state: GameState, territory_id: int) -> bool:
    if not can_add_temple(state, territory_id):
        return False
    state.temple_territory_ids.add(territory_id)
    state.temple_capture_counts.setdefault(territory_id, 0)
    # Transient (jamais serialise) : derniere note de fondation de religion,
    # lue par l'interface de x45 apres un achat de temple.
    state.last_religion_foundation_message = None
    owner = state.territories[territory_id].owner
    if 0 <= owner < state.num_players:
        note = found_religion_if_possible(state, owner, territory_id)
        if note:
            state.last_religion_foundation_message = note
            record_major_event(state, f"Tour {state.turn}: {note}")
    return True


def can_add_cultural_center(state: GameState, territory_id: int) -> bool:
    if not (0 <= territory_id < len(state.territories)):
        return False
    if has_ruin(state, territory_id):
        # La ruine occupe la place : on ne rebatit pas sur ses pierres.
        return False
    return get_cultural_center_count(state, territory_id) < MAX_CULTURAL_CENTERS_PER_TERRITORY


def add_cultural_center(state: GameState, territory_id: int, age: int = 0) -> bool:
    if not can_add_cultural_center(state, territory_id):
        return False
    state.cultural_center_ages.setdefault(territory_id, []).append(max(0, int(age)))
    state.cultural_capture_counts.setdefault(territory_id, 0)
    return True


def get_wonder_name(wonder_type: Optional[str]) -> str:
    definition = WONDER_DEFINITIONS.get(wonder_type or "")
    return str(definition["name"]) if definition else "Merveille inconnue"


def get_wonder_effect(wonder_type: Optional[str]) -> str:
    definition = WONDER_DEFINITIONS.get(wonder_type or "")
    return str(definition["effect"]) if definition else ""


def get_available_wonder_types(state: GameState) -> List[str]:
    built = set(state.wonder_territories)
    return [wonder_type for wonder_type in WONDER_DEFINITIONS if wonder_type not in built]


def get_wonder_science_threshold(state: GameState, player: int) -> int:
    if is_ai_player(state, player):
        return AI_SCIENCE_WONDER_THRESHOLD
    return SCIENCE_WONDER_THRESHOLD


def can_player_build_wonder(state: GameState, player: int) -> bool:
    return has_science_level(state, player, get_wonder_science_threshold(state, player))


def is_cultural_wonder_type(wonder_type: Optional[str]) -> bool:
    definition = WONDER_DEFINITIONS.get(wonder_type or "")
    return bool(definition) and definition.get("kind") == "culture"


def is_late_wonder_type(wonder_type: Optional[str]) -> bool:
    """Merveille tardive : aucun seuil de science ni de culture, mais un tour."""
    definition = WONDER_DEFINITIONS.get(wonder_type or "")
    return bool(definition) and definition.get("kind") == "late"


def can_player_build_late_wonder(state: GameState, player: int) -> bool:
    return state.turn >= LATE_WONDER_FIRST_TURN


def is_ai_wonder_type(wonder_type: Optional[str]) -> bool:
    """Merveille des IA : aucun seuil, un tour d'ouverture, un effet reserve."""
    definition = WONDER_DEFINITIONS.get(wonder_type or "")
    return bool(definition) and definition.get("kind") == "ia"


def is_apocalypse_wonder_type(wonder_type: Optional[str]) -> bool:
    definition = WONDER_DEFINITIONS.get(wonder_type or "")
    return bool(definition) and definition.get("kind") == "apocalypse"


def can_player_build_apocalypse_wonder(state: GameState, player: int) -> bool:
    return state.turn >= APOCALYPSE_FIRST_TURN


def is_post_apocalypse_wonder_type(wonder_type: Optional[str]) -> bool:
    """Merveille d'apres la fin du monde : aucun seuil, aucun tour, un sceau.

    Elles ne s'ouvrent qu'une fois le Sceau de l'Apocalypse ferme. Dans un
    monde ou plus aucune ressource ne repousse, ce sont les deux seuls
    gisements qui restent a prendre.
    """
    definition = WONDER_DEFINITIONS.get(wonder_type or "")
    return bool(definition) and definition.get("kind") == "post_apocalypse"


def can_player_build_post_apocalypse_wonder(state: GameState, player: int) -> bool:
    return is_apocalypse_active(state)


def get_ai_wonder_first_turn(wonder_type: Optional[str]) -> int:
    definition = WONDER_DEFINITIONS.get(wonder_type or "")
    return int(definition.get("first_turn", 0)) if definition else 0


def can_player_build_ai_wonder(state: GameState, player: int, wonder_type: str) -> bool:
    return state.turn >= get_ai_wonder_first_turn(wonder_type)


def get_wonder_cost(state: GameState, player: int, wonder_type: Optional[str]) -> int:
    """Le prix d'une merveille pour ce joueur.

    Les merveilles tardives coutent plus cher a un humain qu'a une IA ; les
    autres gardent leur prix unique.
    """
    if not is_late_wonder_type(wonder_type):
        return WONDER_COST
    return AI_LATE_WONDER_COST if is_ai_player(state, player) else LATE_WONDER_COST


def get_wonder_culture_threshold(state: GameState, player: int) -> int:
    if is_ai_player(state, player):
        return AI_CULTURE_WONDER_THRESHOLD
    return CULTURE_WONDER_THRESHOLD


def can_player_build_cultural_wonder(state: GameState, player: int) -> bool:
    return calculate_player_culture(state, player) >= get_wonder_culture_threshold(state, player)


def register_wonder_construction_turn(state: GameState, player: int) -> None:
    """Note que ce joueur a bati (ou verse) ce tour-ci.

    Le registre vit en memoire de session, pas dans les sauvegardes : un
    versement du Sceau de l'Apocalypse s'y inscrit comme une construction,
    ce qui limite le chantier a une etape par tour.
    """
    if not hasattr(state, "wonder_construction_turns"):
        state.wonder_construction_turns = {}
    state.wonder_construction_turns[player] = state.turn


def get_player_wonders_built(state: GameState, player: int) -> int:
    return int(getattr(state, "player_wonders_built", {}).get(player, 0))


def has_reached_wonder_build_limit(state: GameState, player: int) -> bool:
    return get_player_wonders_built(state, player) >= MAX_WONDERS_BUILT_PER_PLAYER


def is_exempt_from_wonder_build_limit(wonder_type: Optional[str]) -> bool:
    """Le Sceau de l'Apocalypse et les merveilles post-apocalypse restent
    toujours constructibles, quel que soit le nombre de merveilles deja
    baties (regle dictee le 28/11/2026)."""
    return is_apocalypse_wonder_type(wonder_type) or is_post_apocalypse_wonder_type(wonder_type)


def is_blocked_by_wonder_build_limit(state: GameState, player: int, wonder_type: Optional[str]) -> bool:
    if is_exempt_from_wonder_build_limit(wonder_type):
        return False
    return has_reached_wonder_build_limit(state, player)


def has_built_wonder_this_turn(state: GameState, player: int) -> bool:
    """Une seule merveille par joueur et par tour.

    Le registre vit en memoire de session (pas dans les sauvegardes) : il
    est reinitialise au chargement, comme la selection de la boutique.
    """
    return getattr(state, "wonder_construction_turns", {}).get(player) == state.turn


def blocks_second_chancellery(state: GameState, player: int) -> bool:
    """La Chancellerie de Vorlan ferme la porte du Conclave de Thyr.

    Qui la tient deja ne peut pas batir la seconde : le Conclave ne lui
    servirait a rien (pas de cumul), et le lui laisser batir reviendrait a
    le laisser retirer la merveille du jeu pour rien.
    """
    return player_controls_wonder(state, player, FIRST_CHANCELLERY_WONDER)


def can_player_build_wonder_type(state: GameState, player: int, wonder_type: str) -> bool:
    if is_blocked_by_wonder_build_limit(state, player, wonder_type):
        return False
    if is_post_apocalypse_wonder_type(wonder_type):
        return can_player_build_post_apocalypse_wonder(state, player)
    if is_apocalypse_wonder_type(wonder_type):
        return can_player_build_apocalypse_wonder(state, player)
    if is_ai_wonder_type(wonder_type):
        if wonder_type == SECOND_CHANCELLERY_WONDER and blocks_second_chancellery(state, player):
            return False
        return can_player_build_ai_wonder(state, player, wonder_type)
    if is_late_wonder_type(wonder_type):
        return can_player_build_late_wonder(state, player)
    if is_cultural_wonder_type(wonder_type):
        return can_player_build_cultural_wonder(state, player)
    return can_player_build_wonder(state, player)


def get_buildable_wonder_types(state: GameState, player: int) -> List[str]:
    return [
        wonder_type for wonder_type in get_available_wonder_types(state)
        if can_player_build_wonder_type(state, player, wonder_type)
    ]


def get_wonder_type_at_territory(state: GameState, territory_id: int) -> Optional[str]:
    for wonder_type, wonder_territory_id in state.wonder_territories.items():
        if wonder_territory_id == territory_id:
            return wonder_type
    return None


def build_wonder(state: GameState, territory_id: int, wonder_type: str, record_event: bool = True) -> bool:
    if wonder_type not in WONDER_DEFINITIONS:
        return False
    if wonder_type in state.wonder_territories:
        return False
    if not (0 <= territory_id < len(state.territories)):
        return False
    if get_wonder_type_at_territory(state, territory_id) is not None:
        return False
    territory = state.territories[territory_id]
    if territory.owner < 0 or is_onu_player(state, territory.owner):
        return False
    state.wonder_territories[wonder_type] = territory_id
    register_wonder_construction_turn(state, territory.owner)
    if not hasattr(state, "player_wonders_built"):
        state.player_wonders_built = {}
    state.player_wonders_built[territory.owner] = get_player_wonders_built(state, territory.owner) + 1
    wonder_religion_id = get_wonder_religion_id_for_wonder(wonder_type)
    if wonder_religion_id is not None:
        state.religion_foundation_turns[wonder_religion_id] = state.turn
        state.religion_last_spread_turns[wonder_religion_id] = state.turn
        state.religion_holy_sites[wonder_religion_id] = territory_id
        apply_initial_religious_influence(state, wonder_religion_id, territory_id)
    elif wonder_type == "golden_pact_palace":
        enforce_commercial_city_wonder_exclusivity(state)
    elif wonder_type in PERMANENT_BONUS_5_WONDERS:
        # Le gisement prend effet aussitot, et pour toujours : aucun compteur
        # de duree de vie ne le suit (cf. sync_late_resource_lifetimes).
        territory.reinforcement_bonus = PERMANENT_BONUS_5_WONDERS[wonder_type]
        state.bonus_5_spawn_turns.pop(territory_id, None)
    if record_event:
        message = (
            f"Tour {state.turn}: J{territory.owner + 1} construit {get_wonder_name(wonder_type)} "
            f"sur {territory.name}. {get_wonder_effect(wonder_type)}."
        )
        record_major_event(state, message)
        record_replay_snapshot(state, message, force=True)
    return True


# ----------------------------------------------------------------------
# Expansion culturelle
# ----------------------------------------------------------------------

def is_territory_adjacent_to_player(state: GameState, territory_id: int, player: int) -> bool:
    if not (0 <= territory_id < len(state.territories)):
        return False
    return any(
        0 <= neighbor_id < len(state.territories)
        and state.territories[neighbor_id].owner == player
        for neighbor_id in state.territories[territory_id].neighbors
    )


def is_commercial_city_capital(state: GameState, territory_id: int) -> bool:
    if not (0 <= territory_id < len(state.territories)):
        return False
    owner = state.territories[territory_id].owner
    return is_commercial_city_player(state, owner) and get_commercial_city_capital_id(state, owner) == territory_id


def is_commercial_city_territory(state: GameState, territory_id: int) -> bool:
    return is_commercial_city_capital(state, territory_id)


def can_commercial_city_gain_territory(state: GameState, player: int, territory_id: int) -> bool:
    if player not in state.commercial_city_players:
        return True
    if is_capital_immune_to_culture_annexation(state, territory_id):
        return False
    return is_territory_adjacent_to_player(state, territory_id, player)


def get_culture_expansion_target_ids(state: GameState, player: int) -> Set[int]:
    owned_ids = {territory.id for territory in state.territories if territory.owner == player}
    targets: Set[int] = set()
    for territory_id in owned_ids:
        if not (0 <= territory_id < len(state.territories)):
            continue
        for neighbor_id in state.territories[territory_id].neighbors:
            if 0 <= neighbor_id < len(state.territories) and neighbor_id not in owned_ids:
                target_owner = state.territories[neighbor_id].owner
                if target_owner in state.commercial_city_players:
                    continue
                # Une capitale ne s'annexe jamais par la culture, y
                # compris la ville d'origine d'un paradis fiscal.
                if is_capital_immune_to_culture_annexation(state, neighbor_id):
                    continue
                # Ni aucun territoire d'un joueur en paradis fiscal.
                if is_tax_haven_protected_territory(state, neighbor_id):
                    continue
                # Ni le dernier territoire d'un joueur : la culture
                # n'elimine personne.
                if is_player_last_territory(state, neighbor_id):
                    continue
                if can_commercial_city_gain_territory(state, player, neighbor_id):
                    targets.add(neighbor_id)
    return targets


def annex_territory_by_culture(state: GameState, territory_id: int, player: int) -> Optional[int]:
    if not (0 <= territory_id < len(state.territories)):
        return None
    if state.territories[territory_id].owner in state.commercial_city_players:
        return None
    if is_capital_immune_to_culture_annexation(state, territory_id):
        return None
    # Regle dictee : la culture n'entame pas un paradis fiscal.
    if is_tax_haven_protected_territory(state, territory_id):
        return None
    if is_player_last_territory(state, territory_id):
        return None
    if not can_commercial_city_gain_territory(state, player, territory_id):
        return None
    territory = state.territories[territory_id]
    previous_owner = territory.owner
    if previous_owner == player:
        return None
    territory.owner = player

    # L'expansion culturelle est une annexion directe, pas une capture
    # militaire : la garnison et les constructions restent, mais les statuts
    # ONU disparaissent (les vassaux sont une mecanique abandonnee).
    state.sanctuary_territory_ids.discard(territory_id)
    state.submitted_territory_ids.discard(territory_id)
    state.submitted_territory_overlords.pop(territory_id, None)
    state.submitted_territory_created_turns.pop(territory_id, None)
    for territory_ids in state.integrated_submitted_territories.values():
        territory_ids.discard(territory_id)
    return previous_owner


def trigger_culture_expansions_if_due(state: GameState, player: int, rng=random) -> Tuple[List[str], int]:
    if player < 0 or is_onu_player(state, player):
        return [], 0

    culture = calculate_player_culture(state, player)
    previous_milestone = max(0, int(state.culture_expansion_milestones.get(player, 0)) // 50 * 50)
    reached_milestone = max(0, int(culture) // 50 * 50)
    if reached_milestone <= previous_milestone:
        return [], culture

    # Chaque palier de 50 franchi n'annexe plus qu'UN seul territoire
    # voisin, tire au hasard parmi les cibles contigues. Un palier est
    # consomme meme si aucun voisin n'est disponible. Les paliers franchis
    # pendant la vague (centres culturels annexes) sont consommes de la
    # meme facon.
    consumed_milestone = previous_milestone
    annexed_ids: List[int] = []
    while consumed_milestone < reached_milestone:
        consumed_milestone += 50
        target_ids = get_culture_expansion_target_ids(state, player)
        if target_ids:
            territory_id = rng.choice(sorted(target_ids))
            annex_territory_by_culture(state, territory_id, player)
            annexed_ids.append(territory_id)
        culture = calculate_player_culture(state, player)
        reached_milestone = max(reached_milestone, max(0, int(culture) // 50 * 50))
    state.culture_expansion_milestones[player] = reached_milestone

    refresh_last_stand_bonus_state(state)
    enforce_commercial_city_wonder_exclusivity(state)
    refresh_destroyed_commercial_cities(state)
    refresh_eliminated_human_players(state)
    refresh_nation_states(state, trigger_player=player)

    culture = calculate_player_culture(state, player)

    captured_names = ", ".join(state.territories[tid].name for tid in annexed_ids[:6])
    if len(annexed_ids) > 6:
        captured_names += ", ..."
    detail = f" ({captured_names})" if captured_names else ""
    crossed_count = max(1, (reached_milestone - previous_milestone) // 50)
    milestone_label = (
        f"Palier culturel {reached_milestone}"
        if crossed_count == 1
        else f"Paliers culturels franchis jusqu'a {reached_milestone}"
    )
    message = (
        f"{milestone_label}: J{player + 1} annexe au hasard "
        f"{len(annexed_ids)} territoire(s) adjacent(s){detail}."
    )
    record_major_event(state, f"Tour {state.turn}: {message}")
    record_replay_snapshot(state, f"Tour {state.turn}: {message}", force=True)
    return [message], culture


def calculate_cultural_revolution_loss_count(state: GameState, player: int, territory_count: int) -> int:
    protection_level = get_culture_protection_level(state, player)
    if protection_level >= 150:
        return 0
    denominator_by_level = {25: 4, 50: 5, 75: 6, 100: 7, 125: 10}
    denominator = denominator_by_level.get(protection_level, 3)
    return territory_count // denominator


# ----------------------------------------------------------------------
# Cites commerçantes : apparitions et acquisitions
# ----------------------------------------------------------------------

def spawn_pending_commercial_cities(state: GameState, rng=random) -> List[str]:
    spawn_count = max(0, int(state.pending_commercial_city_spawns))
    if spawn_count <= 0 or not state.territories:
        return []
    messages: List[str] = []
    for _ in range(spawn_count):
        # Jamais de CC sur un territoire a merveille : une CC nee sur le
        # Rempart d'Ivoire serait intouchable pour les IA (et pour l'allie
        # du Palais), ce qui peut geler la partie.
        forbidden = (
            set(state.sanctuary_territory_ids)
            | set(state.commercial_city_capital_ids.values())
            | set(state.player_capital_ids.values())
            | set(state.wonder_territories.values())
        )
        candidates = [
            terr for terr in state.territories
            if terr.id not in forbidden
            and terr.owner != state.onu_player_id
        ]
        if not candidates:
            candidates = [
                terr for terr in state.territories
                if terr.owner != state.onu_player_id
                and not is_any_capital_territory(state, terr.id)
                and terr.id not in set(state.wonder_territories.values())
            ]
        candidates = [
            terr for terr in candidates
            if not is_player_last_territory(state, terr.id)
            # Regle dictee : pas de Cite commercante fondee sur le dos
            # d'un joueur en paradis fiscal.
            and not is_tax_haven_protected_territory(state, terr.id)
        ]
        if not candidates:
            break
        territory = rng.choice(candidates)
        previous_owner = territory.owner
        new_player = state.num_players
        state.num_players += 1
        state.base_ai_players.add(new_player)
        state.human_controlled_players.discard(new_player)
        state.auto_controlled_players.discard(new_player)
        state.commercial_city_players.add(new_player)
        state.commercial_city_capital_ids[new_player] = territory.id
        assign_ai_personality_to_player(state, new_player, "aggressive")
        ensure_player_economy(state, new_player)

        # La nouvelle CC reprend le territoire tel quel : meme garnison,
        # meme bonus et memes amenagements.
        state.sanctuary_territory_ids.discard(territory.id)
        territory.owner = new_player

        if previous_owner >= 0 and not any(t.owner == previous_owner for t in state.territories):
            mark_eliminated_player_if_human(state, previous_owner)
        message = f"Tour {state.turn}: nouvelle Cite commercante fondee sur {territory.name} sous le nom J{new_player + 1}."
        record_major_event(state, message)
        messages.append(message)
    state.pending_commercial_city_spawns = max(0, spawn_count - len(messages))
    refresh_last_stand_bonus_state(state)
    refresh_eliminated_human_players(state)
    return messages


def calculate_corruption_surcharge(state: GameState, territory_id: int) -> int:
    surcharge = 0
    if territory_id in state.fortress_territory_ids:
        surcharge += CORRUPTION_FORTRESS_SURCHARGE
    surcharge += get_industrial_structure_count(state, territory_id) * CORRUPTION_INDUSTRIAL_SURCHARGE
    surcharge += get_cultural_center_count(state, territory_id) * CORRUPTION_CULTURAL_CENTER_SURCHARGE
    if territory_id in state.ultra_super_territory_ids or state.territories[territory_id].reinforcement_bonus >= 3:
        surcharge += CORRUPTION_BONUS_TERRITORY_SURCHARGE
    return surcharge


def calculate_corruption_cost(
    state: GameState, terr: Territory, attacker: Optional[int] = None,
) -> Tuple[int, int, int]:
    attacker = state.current_player if attacker is None else attacker
    cost_per_regiment = (
        REDUCED_CORRUPTION_COST_PER_REGIMENT
        if has_culture_advantage(state, attacker, terr.owner)
        else CORRUPTION_COST_PER_REGIMENT
    )
    base_cost = max(1, terr.regiments) * cost_per_regiment
    surcharge = calculate_corruption_surcharge(state, terr.id)
    total = base_cost + surcharge
    if has_tax_haven_corruption_discount(state, attacker):
        total = max(1, total // TAX_HAVEN_CORRUPTION_DIVISOR)
    return total, base_cost, surcharge


def has_tax_haven_corruption_discount(state: GameState, player: int) -> bool:
    """Le joueur est en paradis fiscal : la corruption lui coute moitie prix.

    Les cites commercantes figurent aussi dans ``last_stand_bonus_players``
    (leur cite est une capitale PF) mais ne sont pas concernees : la regle
    vise les joueurs en PF.
    """
    return (
        player in state.last_stand_bonus_players
        and bool(get_player_tax_haven_capital_ids(state, player))
        and not is_commercial_city_player(state, player)
    )


def transfer_territory_to_commercial_city(state: GameState, territory_id: int, player: int) -> None:
    if not (0 <= territory_id < len(state.territories)):
        return
    # Regle dictee : une Cite commercante ne prend rien a un paradis fiscal.
    if is_tax_haven_protected_territory(state, territory_id):
        return
    if not can_commercial_city_gain_territory(state, player, territory_id):
        return
    previous_owner = state.territories[territory_id].owner
    state.sanctuary_territory_ids.discard(territory_id)
    state.submitted_territory_ids.discard(territory_id)
    state.submitted_territory_overlords.pop(territory_id, None)
    state.submitted_territory_created_turns.pop(territory_id, None)
    state.territories[territory_id].owner = player
    if previous_owner >= 0 and not any(t.owner == previous_owner for t in state.territories):
        mark_eliminated_player_if_human(state, previous_owner)
        refresh_eliminated_human_players(state)
    refresh_last_stand_bonus_state(state)


# ----------------------------------------------------------------------
# Ponts (geometrie en cellules, dimensions de cellule en pixels injectees)
# ----------------------------------------------------------------------

def get_bridge_coastal_cells(state: GameState, territory_id: int) -> List[Tuple[int, int]]:
    cache = getattr(state, "bridge_coastal_cells_cache", None)
    if cache is None:
        state.bridge_coastal_cells_cache = {}
        cache = state.bridge_coastal_cells_cache
    if territory_id in cache:
        return cache[territory_id]
    if not (0 <= territory_id < len(state.territories)):
        return []
    coastal = [
        (row, col)
        for row, col in state.territories[territory_id].cells
        if any(state.grid_territory[nr][nc] < 0 for nr, nc in state.neighbors4(row, col))
    ]
    cache[territory_id] = coastal
    return coastal


def bridge_segment_is_over_water(
    state: GameState,
    territory_a: int,
    territory_b: int,
    start: Tuple[int, int],
    end: Tuple[int, int],
) -> bool:
    dr = end[0] - start[0]
    dc = end[1] - start[1]
    steps = max(2, int(max(abs(dr), abs(dc)) * 5))
    crossed_water = False
    reached_b = False
    for index in range(steps + 1):
        ratio = index / steps
        row = max(0, min(state.rows - 1, int(round(start[0] + dr * ratio))))
        col = max(0, min(state.cols - 1, int(round(start[1] + dc * ratio))))
        territory_id = state.grid_territory[row][col]
        if territory_id == territory_a:
            if crossed_water or reached_b:
                return False
        elif territory_id < 0:
            if reached_b:
                return False
            crossed_water = True
        elif territory_id == territory_b:
            if not crossed_water:
                return False
            reached_b = True
        else:
            return False
    return crossed_water and reached_b


def find_bridge_connection_points(
    state: GameState,
    territory_a: int,
    territory_b: int,
    cell_width: float,
    cell_height: float,
) -> Optional[Tuple[Tuple[int, int], Tuple[int, int]]]:
    key = tuple(sorted((int(territory_a), int(territory_b))))
    cache = getattr(state, "bridge_geometry_cache", None)
    if cache is None:
        state.bridge_geometry_cache = {}
        cache = state.bridge_geometry_cache
    if key in cache:
        return cache[key]
    a, b = key
    if a == b or not (0 <= a < len(state.territories) and 0 <= b < len(state.territories)):
        cache[key] = None
        return None
    coast_a = get_bridge_coastal_cells(state, a)
    coast_b = get_bridge_coastal_cells(state, b)
    if not coast_a or not coast_b:
        cache[key] = None
        return None

    min_row_a, max_row_a = min(row for row, _col in coast_a), max(row for row, _col in coast_a)
    min_col_a, max_col_a = min(col for _row, col in coast_a), max(col for _row, col in coast_a)
    min_row_b, max_row_b = min(row for row, _col in coast_b), max(row for row, _col in coast_b)
    min_col_b, max_col_b = min(col for _row, col in coast_b), max(col for _row, col in coast_b)
    row_gap = max(0, min_row_b - max_row_a, min_row_a - max_row_b) * cell_height
    col_gap = max(0, min_col_b - max_col_a, min_col_a - max_col_b) * cell_width
    if math.hypot(row_gap, col_gap) > BRIDGE_MAX_LENGTH_PX:
        cache[key] = None
        return None

    max_distance_sq = BRIDGE_MAX_LENGTH_PX ** 2
    possible_pairs: List[Tuple[float, Tuple[int, int], Tuple[int, int]]] = []
    for cell_a in coast_a:
        ax = (cell_a[1] + 0.5) * cell_width
        ay = (cell_a[0] + 0.5) * cell_height
        for cell_b in coast_b:
            bx = (cell_b[1] + 0.5) * cell_width
            by = (cell_b[0] + 0.5) * cell_height
            distance_sq = (bx - ax) ** 2 + (by - ay) ** 2
            if distance_sq <= max_distance_sq:
                possible_pairs.append((distance_sq, cell_a, cell_b))
    possible_pairs.sort(key=lambda item: item[0])
    for _distance_sq, start, end in possible_pairs:
        if bridge_segment_is_over_water(state, a, b, start, end):
            cache[key] = (start, end)
            return cache[key]
    cache[key] = None
    return None


def get_valid_bridge_candidates(
    state: GameState, cell_width: float, cell_height: float,
) -> List[Tuple[Tuple[int, int], Tuple[Tuple[int, int], Tuple[int, int]]]]:
    candidates = []
    for territory_a in range(len(state.territories)):
        for territory_b in range(territory_a + 1, len(state.territories)):
            key = (territory_a, territory_b)
            if territory_b in state.territories[territory_a].neighbors or key in state.bridge_links:
                continue
            points = find_bridge_connection_points(state, territory_a, territory_b, cell_width, cell_height)
            if points is not None:
                candidates.append((key, points))
    return candidates


def count_buildable_bridges_from_territory(
    state: GameState, territory_id: int, cell_width: float, cell_height: float,
) -> int:
    """Combien de ponts neufs pourraient encore partir de ce territoire.

    Compte les territoires qu'un pont pourrait atteindre : ni deja voisins,
    ni deja relies, et geometriquement joignables (cf.
    ``find_bridge_connection_points``). La propriete des deux rives n'entre
    pas en compte : un pont se construit des qu'on tient une extremite.
    """
    if not (0 <= territory_id < len(state.territories)):
        return 0
    if cell_width <= 0 or cell_height <= 0:
        return 0
    territory = state.territories[territory_id]
    neighbors = set(territory.neighbors)
    total = 0
    for other in range(len(state.territories)):
        if other == territory_id or other in neighbors:
            continue
        if tuple(sorted((territory_id, other))) in state.bridge_links:
            continue
        if find_bridge_connection_points(state, territory_id, other, cell_width, cell_height) is not None:
            total += 1
    return total


def get_territory_graph_distance(state: GameState, start: int, target: int) -> int:
    if start == target:
        return 0
    visited = {start}
    frontier = [(start, 0)]
    while frontier:
        current, distance = frontier.pop(0)
        for neighbor in state.territories[current].neighbors:
            if neighbor == target:
                return distance + 1
            if neighbor not in visited:
                visited.add(neighbor)
                frontier.append((neighbor, distance + 1))
    return len(state.territories) + 1


def add_bridge(
    state: GameState,
    key: Tuple[int, int],
    points: Tuple[Tuple[int, int], Tuple[int, int]],
    fragile: bool = False,
) -> None:
    normalized = tuple(sorted(key))
    state.bridge_links.add(normalized)
    state.bridge_link_points[normalized] = points
    if fragile:
        state.fragile_bridge_links.add(normalized)
    else:
        state.fragile_bridge_links.discard(normalized)
    state.apply_bridge_links_to_neighbors()


def maybe_spawn_random_bridge(
    state: GameState, cell_width: float, cell_height: float, rng=random,
) -> Optional[str]:
    if rng.randint(1, BRIDGE_SPAWN_DENOMINATOR) != 1:
        return None
    candidates = get_valid_bridge_candidates(state, cell_width, cell_height)
    if not candidates:
        return None
    ranked = sorted(
        candidates,
        key=lambda item: get_territory_graph_distance(state, item[0][0], item[0][1]),
        reverse=True,
    )
    preferred_count = max(1, math.ceil(len(ranked) / 4))
    key, points = rng.choice(ranked[:preferred_count])
    add_bridge(state, key, points, fragile=True)
    a, b = key
    message = (
        f"Tour {state.turn}: un pont apparait entre {state.territories[a].name} "
        f"et {state.territories[b].name}."
    )
    record_major_event(state, message)
    record_replay_snapshot(state, message, force=True)
    return message


def maybe_collapse_fragile_bridges(state: GameState, rng=random) -> Optional[str]:
    bridges = sorted(set(state.bridge_links) & set(state.fragile_bridge_links))
    if not bridges or rng.randint(1, BRIDGE_COLLAPSE_DENOMINATOR) != 1:
        return None

    key = rng.choice(bridges)
    a, b = key
    label = ""
    if 0 <= a < len(state.territories) and 0 <= b < len(state.territories):
        label = f"{state.territories[a].name}-{state.territories[b].name}"
    state.bridge_links.discard(key)
    state.fragile_bridge_links.discard(key)
    state.bridge_link_points.pop(key, None)
    state.recompute_neighbors_from_grid()

    message = f"Tour {state.turn}: un pont s'effondre"
    if label:
        message += f" ({label})"
    message += "."
    record_major_event(state, message)
    record_replay_snapshot(state, message, force=True)
    return message


# ----------------------------------------------------------------------
# Expeditions maritimes (attaque a travers une etendue d'eau continue)
# ----------------------------------------------------------------------

def _get_expedition_cache(state: GameState) -> dict:
    cache = getattr(state, "expedition_geometry_cache", None)
    if cache is None:
        cache = {}
        state.expedition_geometry_cache = cache
    return cache


def get_water_body_grid(state: GameState) -> List[List[int]]:
    """Identifie les plans d'eau connexes de la carte.

    Retourne une grille de la taille de la carte : -1 pour la terre, sinon
    l'identifiant du plan d'eau de la cellule. La connexite suit la meme
    adjacence que les territoires (toroidale sur les cartes personnalisees).
    La grille ne change jamais en cours de partie : le resultat est mis en
    cache sur l'etat.
    """
    cache = _get_expedition_cache(state)
    if "bodies" in cache:
        return cache["bodies"]
    body_grid = [[-1] * state.cols for _ in range(state.rows)]
    next_body = 0
    for row in range(state.rows):
        for col in range(state.cols):
            if state.grid_territory[row][col] >= 0 or body_grid[row][col] != -1:
                continue
            body_grid[row][col] = next_body
            stack = [(row, col)]
            while stack:
                current_row, current_col = stack.pop()
                for nr, nc in state.iter_adjacency_neighbors(current_row, current_col):
                    if state.grid_territory[nr][nc] < 0 and body_grid[nr][nc] == -1:
                        body_grid[nr][nc] = next_body
                        stack.append((nr, nc))
            next_body += 1
    cache["bodies"] = body_grid
    return body_grid


def get_territory_coasts_by_water_body(state: GameState, territory_id: int) -> Dict[int, List[Tuple[int, int]]]:
    """Les cellules cotieres d'un territoire, groupees par plan d'eau borde."""
    cache = _get_expedition_cache(state)
    coasts = cache.setdefault("coasts", {})
    if territory_id in coasts:
        return coasts[territory_id]
    result: Dict[int, Set[Tuple[int, int]]] = {}
    if 0 <= territory_id < len(state.territories):
        body_grid = get_water_body_grid(state)
        for row, col in state.territories[territory_id].cells:
            for nr, nc in state.iter_adjacency_neighbors(row, col):
                if state.grid_territory[nr][nc] < 0:
                    result.setdefault(body_grid[nr][nc], set()).add((row, col))
    normalized = {body: sorted(cells) for body, cells in result.items()}
    coasts[territory_id] = normalized
    return normalized


def get_expedition_route_distance(
    state: GameState,
    territory_a: int,
    territory_b: int,
    cell_width: float,
    cell_height: float,
) -> Optional[float]:
    """Distance en pixels de la route maritime entre deux territoires.

    Les deux territoires doivent border un meme plan d'eau connexe ; la
    distance est celle des deux points cotiers les plus proches (centres de
    cellules) donnant sur ce plan d'eau. Sur les cartes personnalisees
    (toroidales), la distance passe par le bord le plus court, comme
    l'adjacence. Retourne None si aucune etendue d'eau continue ne relie
    les deux territoires.
    """
    key = (min(territory_a, territory_b), max(territory_a, territory_b))
    cache = _get_expedition_cache(state)
    routes = cache.setdefault("routes", {})
    if key in routes:
        return routes[key]
    a, b = key
    distance: Optional[float] = None
    if a != b and 0 <= a < len(state.territories) and 0 <= b < len(state.territories):
        coasts_a = get_territory_coasts_by_water_body(state, a)
        coasts_b = get_territory_coasts_by_water_body(state, b)
        toroidal = state.map_mode == "custom"
        best_sq: Optional[float] = None
        for body in sorted(set(coasts_a) & set(coasts_b)):
            for row_a, col_a in coasts_a[body]:
                for row_b, col_b in coasts_b[body]:
                    row_gap = abs(row_a - row_b)
                    col_gap = abs(col_a - col_b)
                    if toroidal:
                        row_gap = min(row_gap, state.rows - row_gap)
                        col_gap = min(col_gap, state.cols - col_gap)
                    dx = col_gap * cell_width
                    dy = row_gap * cell_height
                    distance_sq = dx * dx + dy * dy
                    if best_sq is None or distance_sq < best_sq:
                        best_sq = distance_sq
        if best_sq is not None:
            distance = math.sqrt(best_sq)
    routes[key] = distance
    return distance


def get_territory_border_cells(state: GameState, territory_id: int) -> List[Tuple[int, int]]:
    """Les cellules du territoire qui touchent autre chose que lui-meme.

    La distance minimale entre deux territoires disjoints est toujours
    atteinte sur leurs bords : les comparer suffit, et cela evite de
    parcourir des interieurs entiers.
    """
    cache = _get_expedition_cache(state)
    borders = cache.setdefault("borders", {})
    if territory_id in borders:
        return borders[territory_id]
    cells: List[Tuple[int, int]] = []
    if 0 <= territory_id < len(state.territories):
        for row, col in state.territories[territory_id].cells:
            for neighbor_row, neighbor_col in state.iter_adjacency_neighbors(row, col):
                if state.grid_territory[neighbor_row][neighbor_col] != territory_id:
                    cells.append((row, col))
                    break
        if not cells:
            # Un territoire qui couvre toute la grille n'a pas de bord.
            cells = [tuple(cell) for cell in state.territories[territory_id].cells]
    borders[territory_id] = cells
    return cells


def get_territory_pixel_distance(
    state: GameState,
    territory_a: int,
    territory_b: int,
    cell_width: float,
    cell_height: float,
) -> Optional[float]:
    """Distance a vol d'oiseau, en pixels, entre deux territoires.

    De centre de cellule a centre de cellule, comme les routes maritimes,
    et par le bord le plus court sur les cartes personnalisees (toroidales).
    Contrairement a une route maritime, elle ne demande aucune eau commune :
    un missile survole ce qu'il veut.
    """
    if not (0 <= territory_a < len(state.territories)):
        return None
    if not (0 <= territory_b < len(state.territories)):
        return None
    if territory_a == territory_b:
        return 0.0
    toroidal = state.map_mode == "custom"
    cells_b = get_territory_border_cells(state, territory_b)
    best_sq: Optional[float] = None
    for row_a, col_a in get_territory_border_cells(state, territory_a):
        for row_b, col_b in cells_b:
            row_gap = abs(row_a - row_b)
            col_gap = abs(col_a - col_b)
            if toroidal:
                row_gap = min(row_gap, state.rows - row_gap)
                col_gap = min(col_gap, state.cols - col_gap)
            dx = col_gap * cell_width
            dy = row_gap * cell_height
            distance_sq = dx * dx + dy * dy
            if best_sq is None or distance_sq < best_sq:
                best_sq = distance_sq
    return math.sqrt(best_sq) if best_sq is not None else None


def get_distance_to_nearest_owned_territory(
    state: GameState,
    territory_id: int,
    player: int,
    cell_width: float,
    cell_height: float,
) -> Optional[float]:
    """Distance en pixels du territoire le plus proche appartenant au joueur."""
    if is_territory_adjacent_to_player(state, territory_id, player):
        # Voisins immediats : inutile de mesurer, c'est le minimum possible.
        return 0.0
    best: Optional[float] = None
    for terr in state.territories:
        if terr.owner != player or terr.id == territory_id:
            continue
        distance = get_territory_pixel_distance(
            state, territory_id, terr.id, cell_width, cell_height,
        )
        if distance is not None and (best is None or distance < best):
            best = distance
    return best


def get_nearest_owned_territory(
    state: GameState,
    territory_id: int,
    player: int,
    cell_width: float,
    cell_height: float,
) -> Optional[Territory]:
    """Le territoire du joueur le plus proche d'une case donnee.

    Un voisin immediat gagne d'office ; sinon on mesure en pixels. Sert a
    savoir d'ou part un missile, ce qui n'a aucune incidence sur la regle
    (la portee se compte depuis l'ensemble des terres) mais donne au tir
    une origine a montrer.
    """
    best: Optional[Territory] = None
    best_distance: Optional[float] = None
    for terr in state.territories:
        if terr.owner != player or terr.id == territory_id:
            continue
        if terr.id in state.territories[territory_id].neighbors:
            return terr
        distance = get_territory_pixel_distance(
            state, territory_id, terr.id, cell_width, cell_height,
        )
        if distance is None:
            continue
        if best_distance is None or distance < best_distance:
            best, best_distance = terr, distance
    return best


def get_expedition_risk_faces(distance_px: float) -> Tuple[int, ...]:
    """Les faces perdantes (25/50/75/100 %) du de a 64 faces pour une distance."""
    for max_distance, faces in EXPEDITION_RISK_TIERS:
        if max_distance is None or distance_px <= max_distance:
            return faces
    return EXPEDITION_RISK_TIERS[-1][1]


def can_player_launch_expeditions(state: GameState, player: int) -> bool:
    """Ce joueur a-t-il le droit d'embarquer en ce moment de la partie ?

    Les Cites commercantes restent a quai jusqu'au tour
    ``COMMERCIAL_CITY_EXPEDITION_FIRST_TURN`` : leurs debarquements de debut
    de partie faisaient trop mal aux joueurs humains.
    """
    if is_commercial_city_player(state, player):
        return state.turn >= COMMERCIAL_CITY_EXPEDITION_FIRST_TURN
    return True


def can_launch_expedition(
    state: GameState,
    src: Territory,
    dst: Territory,
    cell_width: float,
    cell_height: float,
) -> bool:
    """Une expedition maritime de ``src`` vers ``dst`` est-elle possible ?

    Memes conditions qu'une attaque classique, sauf l'adjacence : la cible
    ne doit PAS etre voisine (les voisins s'attaquent normalement) et les
    deux territoires doivent border la meme etendue d'eau continue. Les
    Cites commercantes n'embarquent pas avant le tour
    ``COMMERCIAL_CITY_EXPEDITION_FIRST_TURN``.
    """
    if is_colonized_player(state, state.current_player):
        return False
    if not can_player_launch_expeditions(state, state.current_player):
        return False
    if (
        src.owner != state.current_player
        or dst.owner == state.current_player
        or src.id == dst.id
        or dst.id in src.neighbors
        or src.regiments < 2
    ):
        return False
    if is_ai_player(state, src.owner) and is_territory_protected_from_ai_attacks(state, dst.id):
        return False
    if is_human_player_id(state, src.owner) and is_territory_protected_from_human_attacks(state, dst.id):
        return False
    if is_attack_blocked_by_alliance(state, src.owner, dst.owner):
        return False
    return get_expedition_route_distance(state, src.id, dst.id, cell_width, cell_height) is not None


def has_any_expedition_target(
    state: GameState,
    src: Territory,
    cell_width: float,
    cell_height: float,
) -> bool:
    """Une expedition maritime peut-elle partir de ``src`` vers une cible ?

    Sert aux interfaces : un territoire sans ennemi voisin reste un
    attaquant valable s'il peut embarquer par-dela les mers.
    """
    return any(
        can_launch_expedition(state, src, dst, cell_width, cell_height)
        for dst in state.territories
    )


def get_expedition_preview(
    state: GameState,
    src: Territory,
    dst: Territory,
    cell_width: float,
    cell_height: float,
) -> Optional[dict]:
    """L'apercu de l'encart de confirmation : distance, flotte et chances.

    Retourne None si l'expedition est impossible.
    """
    if not can_launch_expedition(state, src, dst, cell_width, cell_height):
        return None
    distance = get_expedition_route_distance(state, src.id, dst.id, cell_width, cell_height)
    faces = get_expedition_risk_faces(distance)
    return {
        "source": src.id,
        "cible": dst.id,
        "distance": round(distance, 1),
        "flotte": src.regiments - 1,
        "faces": EXPEDITION_DIE_FACES,
        "faces_indemne": EXPEDITION_DIE_FACES - sum(faces),
        "faces_pertes": {
            str(percent): count
            for percent, count in zip(EXPEDITION_LOSS_PERCENTS, faces)
        },
    }


def roll_sea_crossing_losses(
    fleet_size: int, distance_px: Optional[float], rng=random,
) -> Tuple[int, int, int]:
    """Tire le de a 64 faces d'une traversee et en deduit les pertes.

    Partage par les expeditions d'attaque et les transports maritimes de fin
    de tour : meme de, memes paliers de distance, meme arrondi (au plus
    proche, avec au moins un regiment perdu des qu'il y a sinistre).
    Retourne ``(jet, pourcentage_de_pertes, regiments_perdus)``.
    """
    faces = get_expedition_risk_faces(distance_px)
    roll = rng.randint(1, EXPEDITION_DIE_FACES)
    loss_percent = 0
    threshold = 0
    for percent, count in zip(EXPEDITION_LOSS_PERCENTS, faces):
        threshold += count
        if roll <= threshold:
            loss_percent = percent
            break
    if loss_percent == 0:
        regiments_lost = 0
    else:
        regiments_lost = min(
            fleet_size, max(1, int(fleet_size * loss_percent / 100 + 0.5)),
        )
    return roll, loss_percent, regiments_lost


@dataclass
class ExpeditionCrossing:
    """Resultat de la traversee (jet du de a 64 faces), avant le debarquement."""

    src_id: int
    dst_id: int
    distance_px: float
    fleet_size: int        # regiments embarques (tout sauf 1)
    roll: int              # le jet du de a 64 faces
    loss_percent: int      # 0, 25, 50, 75 ou 100
    regiments_lost: int
    survivors: int
    destroyed: bool        # plus personne pour debarquer
    message: str = ""


def resolve_expedition_crossing(
    state: GameState,
    src: Territory,
    dst: Territory,
    cell_width: float,
    cell_height: float,
    rng=random,
) -> ExpeditionCrossing:
    """Embarque tous les regiments de ``src`` sauf un et resout la traversee.

    Mute l'etat : apres l'appel, ``src.regiments`` vaut 1 + survivants (la
    flotte au large reste comptee sur son port d'attache le temps du
    debarquement). Le combat se resout ensuite passe par passe par
    l'appelant via ``resolve_attack_once(..., max_attack_dice=
    EXPEDITION_MAX_ATTACK_DICE)`` tant que ``can_attack_specific_target(...,
    ignore_adjacency=True)`` : la flotte ne peut pas battre en retraite,
    elle conquiert ou disparait.
    """
    distance = get_expedition_route_distance(state, src.id, dst.id, cell_width, cell_height)
    fleet_size = src.regiments - 1
    roll, loss_percent, regiments_lost = roll_sea_crossing_losses(
        fleet_size, distance, rng,
    )
    survivors = fleet_size - regiments_lost
    src.regiments = 1 + survivors
    destroyed = survivors <= 0
    if destroyed:
        message = (
            f"Expedition maritime de {src.name} vers {dst.name} : naufrage en mer, "
            f"les {fleet_size} regiment(s) embarques disparaissent sans combattre."
        )
        record_major_event(state, f"Tour {state.turn}: {message}")
    elif regiments_lost:
        message = (
            f"Expedition maritime de {src.name} vers {dst.name} : sinistre en mer, "
            f"{regiments_lost} regiment(s) perdus ({loss_percent} % de la flotte). "
            f"{survivors} regiment(s) debarquent."
        )
    else:
        message = (
            f"Expedition maritime de {src.name} vers {dst.name} : traversee indemne, "
            f"{survivors} regiment(s) debarquent."
        )
    record_replay_snapshot(
        state,
        f"Tour {state.turn} - expedition maritime de J{src.owner + 1} : "
        f"{src.name} vers {dst.name}",
        force=True,
    )
    return ExpeditionCrossing(
        src.id, dst.id, distance, fleet_size, roll, loss_percent,
        regiments_lost, survivors, destroyed, message,
    )


# ----------------------------------------------------------------------
# Transports maritimes (phase de deplacement)
# ----------------------------------------------------------------------

def get_sea_transport_max_regiments(state: GameState, src: Territory) -> int:
    """Combien de regiments ``src`` peut embarquer maintenant.

    Deux plafonds : la garnison (il reste toujours au moins 1 regiment sur
    place, comme pour un deplacement terrestre) et le quota de deplacements
    de fin de tour encore disponible — chaque regiment transporte coute un
    deplacement.
    """
    if src.owner != state.current_player:
        return 0
    budget = get_end_turn_move_limit(state) - state.turn_move_count
    return max(0, min(src.regiments - 1, budget))


def can_transport_by_sea(
    state: GameState,
    src: Territory,
    dst: Territory,
    cell_width: float,
    cell_height: float,
) -> bool:
    """Un transport maritime de ``src`` vers ``dst`` est-il possible ?

    Memes conditions qu'un deplacement de fin de tour (deux territoires du
    joueur courant, garnison suffisante, quota disponible) sauf la continuite
    terrestre : elle doit justement manquer — si une chaine de territoires
    allies relie les deux, le deplacement ordinaire suffit et ne risque
    rien. Les deux territoires doivent border la meme etendue d'eau
    continue, comme pour une expedition d'attaque.
    """
    if src.id == dst.id:
        return False
    if src.owner != state.current_player or dst.owner != state.current_player:
        return False
    if get_sea_transport_max_regiments(state, src) <= 0:
        return False
    if can_move_between(state, src, dst):
        return False
    return get_expedition_route_distance(state, src.id, dst.id, cell_width, cell_height) is not None


def has_any_sea_transport_target(
    state: GameState,
    src: Territory,
    cell_width: float,
    cell_height: float,
) -> bool:
    """``src`` peut-il embarquer des troupes vers un territoire a lui ?

    Sert aux interfaces : elles n'annoncent le transport que s'il existe une
    destination possible.
    """
    return any(
        can_transport_by_sea(state, src, dst, cell_width, cell_height)
        for dst in state.territories
    )


def get_sea_transport_preview(
    state: GameState,
    src: Territory,
    dst: Territory,
    regiments: int,
    cell_width: float,
    cell_height: float,
) -> Optional[dict]:
    """L'apercu de l'encart « Entreprendre un voyage a travers les oceans ? ».

    Memes chances qu'une expedition d'attaque (de a 64 faces, paliers de
    distance). ``regiments`` est ramene entre 1 et le maximum autorise.
    Retourne None si le transport est impossible.
    """
    if not can_transport_by_sea(state, src, dst, cell_width, cell_height):
        return None
    maximum = get_sea_transport_max_regiments(state, src)
    try:
        embarques = int(regiments)
    except (TypeError, ValueError):
        embarques = 1
    embarques = max(1, min(embarques, maximum))
    distance = get_expedition_route_distance(state, src.id, dst.id, cell_width, cell_height)
    faces = get_expedition_risk_faces(distance)
    return {
        "source": src.id,
        "cible": dst.id,
        "distance": round(distance, 1),
        "regiments": embarques,
        "maximum": maximum,
        "faces": EXPEDITION_DIE_FACES,
        "faces_indemne": EXPEDITION_DIE_FACES - sum(faces),
        "faces_pertes": {
            str(percent): count
            for percent, count in zip(EXPEDITION_LOSS_PERCENTS, faces)
        },
    }


@dataclass
class SeaTransportResult:
    """Resultat d'un transport maritime de fin de tour."""

    src_id: int
    dst_id: int
    distance_px: float
    embarked: int          # regiments partis du territoire source
    roll: int              # le jet du de a 64 faces
    loss_percent: int      # 0, 25, 50, 75 ou 100
    regiments_lost: int
    survivors: int         # regiments effectivement debarques
    destroyed: bool        # plus personne n'arrive a bon port
    moves_spent: int       # deplacements consommes (= regiments embarques)
    message: str = ""


def resolve_sea_transport(
    state: GameState,
    src: Territory,
    dst: Territory,
    regiments: int,
    cell_width: float,
    cell_height: float,
    rng=random,
) -> Optional[SeaTransportResult]:
    """Transporte ``regiments`` de ``src`` vers ``dst`` par la mer.

    Mute l'etat : les regiments embarques quittent la source, les survivants
    arrivent a destination, et le quota de deplacements est debite du nombre
    embarque — ceux qui ont peri en mer avaient bel et bien pris le large.
    Retourne None si le transport n'est pas permis.
    """
    if not can_transport_by_sea(state, src, dst, cell_width, cell_height):
        return None
    maximum = get_sea_transport_max_regiments(state, src)
    try:
        embarked = int(regiments)
    except (TypeError, ValueError):
        return None
    if embarked < 1:
        return None
    embarked = min(embarked, maximum)

    distance = get_expedition_route_distance(state, src.id, dst.id, cell_width, cell_height)
    roll, loss_percent, regiments_lost = roll_sea_crossing_losses(embarked, distance, rng)
    survivors = embarked - regiments_lost

    src.regiments -= embarked
    dst.regiments += survivors
    state.turn_move_count += embarked
    destroyed = survivors <= 0

    if destroyed:
        message = (
            f"Transport maritime de {src.name} vers {dst.name} : naufrage en mer, "
            f"les {embarked} regiment(s) embarques disparaissent corps et biens."
        )
        record_major_event(state, f"Tour {state.turn}: {message}")
    elif regiments_lost:
        message = (
            f"Transport maritime de {src.name} vers {dst.name} : sinistre en mer, "
            f"{regiments_lost} regiment(s) perdus ({loss_percent} % du convoi). "
            f"{survivors} regiment(s) arrivent a bon port."
        )
    else:
        message = (
            f"Transport maritime de {src.name} vers {dst.name} : traversee indemne, "
            f"{survivors} regiment(s) arrivent a bon port."
        )
    record_replay_snapshot(
        state,
        f"Tour {state.turn} - transport maritime de J{src.owner + 1} : "
        f"{src.name} vers {dst.name}",
        force=True,
    )
    return SeaTransportResult(
        src.id, dst.id, distance, embarked, roll, loss_percent,
        regiments_lost, survivors, destroyed, embarked, message,
    )


# ----------------------------------------------------------------------
# Ressources programmees et marche
# ----------------------------------------------------------------------

def count_bonus_5_resources(state: GameState) -> int:
    return sum(1 for terr in state.territories if terr.reinforcement_bonus == 5)


def count_precious_mineral_mines(state: GameState) -> int:
    return len(state.precious_mineral_mine_ids)


def spawn_bonus_5_resource(
    state: GameState, rng=random, exclude: Optional[int] = None,
) -> Optional[str]:
    """Pose une ressource +5 sur un territoire tire au hasard.

    ``exclude`` ecarte un territoire du tirage : le gisement qui vient de
    s'epuiser ne peut pas se rallumer sur place. Sous le sceau de
    l'Apocalypse, plus rien ne repousse.
    """
    if is_apocalypse_active(state):
        return None
    candidates = [
        terr for terr in state.territories
        if terr.owner >= 0
        and not is_onu_player(state, terr.owner)
        and not is_sanctuary_territory(state, terr.id)
        and terr.reinforcement_bonus == 1
        and terr.id != exclude
    ]
    if not candidates:
        return None
    territory = rng.choice(candidates)
    territory.reinforcement_bonus = 5
    state.bonus_5_spawn_turns[territory.id] = state.turn
    return (
        f"une ressource +5 apparait sur {territory.name} "
        f"(5 renforts par tour, plafond militaire porte a 200, "
        f"epuisee dans {LATE_RESOURCE_LIFETIME_TURNS} tours)"
    )


def spawn_precious_mineral_mine(
    state: GameState, rng=random, exclude: Optional[int] = None,
) -> Optional[str]:
    """Pose une mine de minerais precieux sur un territoire tire au hasard.

    ``exclude`` ecarte un territoire du tirage : la mine qui vient de
    s'epuiser ne peut pas se reouvrir sur place. Sous le sceau de
    l'Apocalypse, plus aucune ne se rouvre.
    """
    if is_apocalypse_active(state):
        return None
    candidates = [
        terr for terr in state.territories
        if terr.owner >= 0
        and not is_onu_player(state, terr.owner)
        and not is_sanctuary_territory(state, terr.id)
        and terr.id not in state.precious_mineral_mine_ids
        and terr.id != exclude
    ]
    if not candidates:
        return None
    territory = rng.choice(candidates)
    state.precious_mineral_mine_ids.add(territory.id)
    state.precious_mineral_mine_spawn_turns[territory.id] = state.turn
    return (
        f"une mine de minerais precieux apparait sur {territory.name} "
        f"({PRECIOUS_MINERAL_MINE_INCOME} ecus par tour, "
        f"epuisee dans {LATE_RESOURCE_LIFETIME_TURNS} tours)"
    )


def get_territory_name_or_default(state: GameState, territory_id: int) -> str:
    if 0 <= territory_id < len(state.territories):
        return state.territories[territory_id].name
    return "un territoire disparu"


def get_late_resource_remaining_turns(
    state: GameState, territory_id: int, kind: str,
) -> Optional[int]:
    """Tours restants avant l'epuisement d'une ressource tardive.

    ``kind`` vaut "bonus_5" ou "mine". Retourne None si le territoire ne
    porte pas cette ressource, ou si son compteur n'a pas encore ete cale
    (sauvegarde ancienne : il le sera au prochain changement de tour).
    """
    spawn_turns = (
        state.bonus_5_spawn_turns if kind == "bonus_5"
        else state.precious_mineral_mine_spawn_turns
    )
    spawn_turn = spawn_turns.get(territory_id)
    if spawn_turn is None:
        return None
    return max(0, LATE_RESOURCE_LIFETIME_TURNS - (state.turn - int(spawn_turn)))


def _replacement_note(spawn, state: GameState, rng, expired_id: int, remaining: int) -> str:
    """Fait apparaitre le remplacant d'un gisement epuise, et le raconte.

    Rien n'est remplace si la sorte est deja au plafond : c'est ainsi qu'une
    partie commencee avec quatre gisements revient a trois.
    """
    if remaining >= LATE_RESOURCE_TARGET_COUNT:
        return (
            f" et n'est pas remplacee : il en reste {remaining}, "
            f"le maximum desormais en jeu."
        )
    arrival = spawn(state, rng, exclude=expired_id)
    if arrival:
        return f" ; {arrival}."
    return " (aucun territoire libre pour la remplacer)."


def rotate_expired_late_resources(state: GameState, rng=random) -> List[str]:
    """Epuise les ressources tardives arrivees au bout de leurs vingt tours.

    Chaque gisement epuise est aussitot remplace par un equivalent sur un
    autre territoire tire au hasard : le nombre de ressources en jeu ne
    change pas, seule leur position tourne.
    """
    sync_late_resource_lifetimes(state)
    messages: List[str] = []

    for territory_id, spawn_turn in sorted(state.bonus_5_spawn_turns.items()):
        if state.turn - spawn_turn < LATE_RESOURCE_LIFETIME_TURNS:
            continue
        state.bonus_5_spawn_turns.pop(territory_id, None)
        name = get_territory_name_or_default(state, territory_id)
        if 0 <= territory_id < len(state.territories):
            terr = state.territories[territory_id]
            if terr.reinforcement_bonus == 5:
                terr.reinforcement_bonus = 1
        messages.append(
            f"Tour {state.turn}: la ressource +5 de {name} est epuisee apres "
            f"{LATE_RESOURCE_LIFETIME_TURNS} tours"
            + _replacement_note(
                spawn_bonus_5_resource, state, rng, territory_id,
                count_bonus_5_resources(state),
            )
        )

    for territory_id, spawn_turn in sorted(state.precious_mineral_mine_spawn_turns.items()):
        if state.turn - spawn_turn < LATE_RESOURCE_LIFETIME_TURNS:
            continue
        state.precious_mineral_mine_spawn_turns.pop(territory_id, None)
        name = get_territory_name_or_default(state, territory_id)
        state.precious_mineral_mine_ids.discard(territory_id)
        messages.append(
            f"Tour {state.turn}: la mine de {name} est epuisee apres "
            f"{LATE_RESOURCE_LIFETIME_TURNS} tours"
            + _replacement_note(
                spawn_precious_mineral_mine, state, rng, territory_id,
                count_precious_mineral_mines(state),
            )
        )

    return messages


def maybe_spawn_scheduled_resources(state: GameState, rng=random) -> List[str]:
    """Fait apparaitre les ressources prevues au debut d'un nouveau tour global,
    et fait tourner celles qui arrivent au bout de leur duree de vie.

    En version simplifiee, seules les ressources +5 apparaissent : les mines
    de minerais precieux ne rapportent que des ecus.
    """
    messages: List[str] = []

    if (
        state.turn in BONUS_5_SPAWN_TURNS
        and count_bonus_5_resources(state) < LATE_RESOURCE_TARGET_COUNT
    ):
        arrival = spawn_bonus_5_resource(state, rng)
        if arrival:
            messages.append(f"Tour {state.turn}: {arrival}.")

    if (
        not is_simple_mode(state)
        and state.turn in PRECIOUS_MINERAL_MINE_SPAWN_TURNS
        and count_precious_mineral_mines(state) < LATE_RESOURCE_TARGET_COUNT
    ):
        arrival = spawn_precious_mineral_mine(state, rng)
        if arrival:
            messages.append(f"Tour {state.turn}: {arrival}.")

    messages.extend(rotate_expired_late_resources(state, rng))

    for message in messages:
        record_major_event(state, message)
    if messages:
        record_replay_snapshot(state, " | ".join(messages), force=True)
    return messages


def maybe_spawn_random_fortress(state: GameState, rng=random) -> Optional[str]:
    """Fait reapparaitre une forteresse (version simplifiee uniquement).

    Sans boutique, le stock de forteresses ne peut que diminuer : chacune est
    detruite a sa troisieme capture (``register_special_capture``). Ce tirage
    de debut de tour global en repose une ailleurs tant qu'il en reste moins
    que la cible, ponderee par la connectivite du territoire comme a la mise
    en place. Aucune exclusion : un sanctuaire ONU peut en recevoir une, comme
    c'est deja le cas au placement initial.
    """
    if not is_simple_mode(state):
        return None
    if len(state.fortress_territory_ids) >= SIMPLE_FORTRESS_TARGET_COUNT:
        return None
    if rng.randint(1, SIMPLE_FORTRESS_SPAWN_DENOMINATOR) != 1:
        return None

    candidates = [
        terr for terr in state.territories
        if terr.id not in state.fortress_territory_ids
    ]
    if not candidates:
        return None
    weights = [max(1, len(terr.neighbors)) ** 2 for terr in candidates]
    pick = rng.uniform(0, sum(weights))
    chosen = candidates[-1]
    running = 0.0
    for terr, weight in zip(candidates, weights):
        running += weight
        if pick <= running:
            chosen = terr
            break

    state.fortress_territory_ids.add(chosen.id)
    state.fortress_capture_counts[chosen.id] = 0
    message = (
        f"Tour {state.turn}: une forteresse est batie sur {chosen.name} "
        f"(3 des en defense des 3 regiments, detruite apres 3 captures)."
    )
    record_major_event(state, message)
    record_replay_snapshot(state, message, force=True)
    return message


def maybe_trigger_market_event(state: GameState, rng=random) -> Optional[str]:
    if not state.player_money:
        return None
    event_type: Optional[str] = None
    if rng.randint(1, 50) == 1:
        event_type = "crash"
    elif rng.randint(1, 10) == 1:
        event_type = "crise"
    if event_type is None:
        return None

    total_lost = 0
    # La Banque de Threl : son controleur IA traverse le krach sans rien
    # perdre. Personne d'autre n'y echappe, pas meme l'humain qui l'a batie.
    abrite = get_ai_wonder_controller(state, "threl_bank")
    # Regle dictee : un joueur en paradis fiscal ne perd jamais d'argent
    # dans une crise ou un krach boursier.
    tax_haven_players = sorted(
        player for player in state.player_money
        if is_tax_haven_player(state, player)
    )
    for player in list(state.player_money):
        if player == abrite or player in tax_haven_players:
            continue
        current = state.player_money[player]
        lost = (current * 2) // 3 if event_type == "crash" else current // 3
        state.player_money[player] = current - lost
        total_lost += lost
    if event_type == "crash":
        message = f"Tour {state.turn}: crash boursier. Deux tiers des ecus economises partent en fumee ({total_lost} ecu(s) perdus)."
    else:
        message = f"Tour {state.turn}: crise boursiere. Un tiers des ecus economises part en fumee ({total_lost} ecu(s) perdus)."
    if abrite is not None:
        message += f" J{abrite + 1} n'y perd rien : la {get_wonder_name('threl_bank')} tient."
    if tax_haven_players:
        abris = ", ".join(f"J{player + 1}" for player in tax_haven_players)
        message += f" {abris} n'y perd rien : un paradis fiscal ne connait pas la crise."
    record_major_event(state, message)
    return message


def is_apocalypse_active(state: GameState) -> bool:
    """Le sceau est-il ferme ? Alors le monde vit son age de tenebres."""
    return "apocalypse_seal" in state.wonder_territories


def get_apocalypse_site_stages(state: GameState, territory_id: int) -> int:
    """Les versements deja faits sur ce territoire, s'ils tiennent encore.

    Un chantier n'appartient pas au territoire mais a celui qui l'a commence :
    si la terre a change de main, il ne vaut plus rien (le balayage de fin de
    tour, ``purge_lost_apocalypse_sites``, le fait disparaitre).
    """
    stages = int(state.apocalypse_site_stages.get(territory_id, 0))
    if stages <= 0:
        return 0
    owner = state.apocalypse_site_owners.get(territory_id)
    if owner is None or not (0 <= territory_id < len(state.territories)):
        return 0
    if state.territories[territory_id].owner != owner:
        return 0
    return stages


def clear_apocalypse_site(state: GameState, territory_id: int) -> None:
    state.apocalypse_site_stages.pop(territory_id, None)
    state.apocalypse_site_owners.pop(territory_id, None)


def purge_lost_apocalypse_sites(state: GameState) -> List[str]:
    """Rase les chantiers dont le territoire a change de main.

    Prendre le territoire d'un rival, c'est detruire son chantier, pas en
    heriter : les versements sont perdus pour tout le monde. Le balayage
    passe une fois par tour de jeu.
    """
    messages: List[str] = []
    for territory_id in sorted(state.apocalypse_site_stages):
        owner = state.apocalypse_site_owners.get(territory_id)
        if owner is None or not (0 <= territory_id < len(state.territories)):
            clear_apocalypse_site(state, territory_id)
            continue
        if state.territories[territory_id].owner == owner:
            continue
        stages = int(state.apocalypse_site_stages.get(territory_id, 0))
        clear_apocalypse_site(state, territory_id)
        message = (
            f"Tour {state.turn}: le chantier du {get_wonder_name('apocalypse_seal')} "
            f"de J{owner + 1} sur {get_territory_name_or_default(state, territory_id)} "
            f"est rase avec la prise du territoire ({stages} versement(s) perdus)."
        )
        record_major_event(state, message)
        messages.append(message)
    return messages


def trigger_apocalypse(state: GameState, territory_id: int) -> str:
    """Ferme le sceau : le monde bascule dans son age de tenebres.

    Tout se divise par dix d'un coup pour la science deja acquise, puis a
    chaque tour pour la culture, la science et les revenus. Les ressources
    tardives s'eteignent — et ne reapparaissent plus. Seul le territoire du
    sceau y gagne : cinq renforts et cent ecus par tour, hors division.

    Les religions ne bougent pas : elles se repandent, convertissent et
    gagnent comme avant. Ce sont les comptes du monde qui s'effondrent, pas
    les croyances.
    """
    state.apocalypse_site_stages.clear()
    state.apocalypse_site_owners.clear()
    build_wonder(state, territory_id, "apocalypse_seal", record_event=False)

    for player in list(state.player_science):
        state.player_science[player] = int(state.player_science[player]) // APOCALYPSE_DIVISOR

    for terr in state.territories:
        if terr.reinforcement_bonus == 5:
            terr.reinforcement_bonus = 1
    state.bonus_5_spawn_turns.clear()
    state.precious_mineral_mine_ids.clear()
    state.precious_mineral_mine_spawn_turns.clear()

    if 0 <= territory_id < len(state.territories):
        state.territories[territory_id].reinforcement_bonus = (
            APOCALYPSE_TERRITORY_REINFORCEMENT_BONUS
        )

    nom = get_territory_name_or_default(state, territory_id)
    proprietaire = state.territories[territory_id].owner if 0 <= territory_id < len(state.territories) else -1
    message = (
        f"Tour {state.turn}: le {get_wonder_name('apocalypse_seal')} se ferme sur {nom}. "
        f"Le monde entre dans son age de tenebres : culture, science et revenus divises "
        f"par {APOCALYPSE_DIVISOR} pour tous, ressources +5 et mines de minerais precieux "
        f"eteintes a jamais. Seul {nom} prospere : {APOCALYPSE_TERRITORY_REINFORCEMENT_BONUS} "
        f"renforts et {APOCALYPSE_TERRITORY_INCOME} ecus par tour pour J{proprietaire + 1}."
    )
    record_major_event(state, message)
    return message


def advance_apocalypse_site(state: GameState, territory_id: int, player: int) -> Optional[str]:
    """Un versement de plus sur ce chantier, et le sceau si c'est le dernier.

    Chaque versement est annonce a tous : le chantier ne se cache pas, c'est
    tout son interet. Un chantier commence par quelqu'un d'autre est rase et
    repart de zero — on ne reprend pas le travail d'un rival.
    """
    if is_apocalypse_active(state):
        return None
    if not (0 <= territory_id < len(state.territories)):
        return None
    if state.apocalypse_site_owners.get(territory_id) != player:
        clear_apocalypse_site(state, territory_id)
    stages = get_apocalypse_site_stages(state, territory_id) + 1
    nom = get_territory_name_or_default(state, territory_id)
    # Un versement compte comme une construction : c'est ce qui limite le
    # chantier a une etape par tour, du cote des IA comme de la boutique.
    register_wonder_construction_turn(state, player)
    if stages >= APOCALYPSE_STAGES:
        return trigger_apocalypse(state, territory_id)
    state.apocalypse_site_stages[territory_id] = stages
    state.apocalypse_site_owners[territory_id] = player
    restants = APOCALYPSE_STAGES - stages
    message = (
        f"Tour {state.turn}: J{player + 1} avance le chantier du "
        f"{get_wonder_name('apocalypse_seal')} sur {nom} ({stages}/{APOCALYPSE_STAGES}). "
        f"Encore {restants} versement(s) avant que le monde s'eteigne."
    )
    record_major_event(state, message)
    return message


def is_permanent_bonus_5_wonder_territory(state: GameState, territory_id: int) -> bool:
    """Ce territoire porte-t-il une merveille a +5 perpetuel ?

    Le Sceau de l'Apocalypse et le Bastion de Cendres donnent cinq renforts
    comme une ressource +5, mais ils n'en sont pas : ils ne s'epuisent pas
    au bout de vingt tours, et rien ne les remplace ailleurs. Les ressources
    tardives doivent donc les ignorer.
    """
    return any(
        state.wonder_territories.get(wonder_type) == territory_id
        for wonder_type in PERMANENT_BONUS_5_WONDERS
    )


def ensure_permanent_wonder_reinforcement_bonuses(state: GameState) -> None:
    """Redonne leurs cinq renforts aux territoires qui les ont perdus.

    Les parties commencees avant le correctif ont vu le bonus du Sceau
    s'eteindre au bout de vingt tours, traite comme une ressource tardive.
    Le remettre a chaque changement de tour repare ces parties-la sans rien
    demander, et ne coute rien aux autres : la valeur y est deja bonne.
    """
    for wonder_type, bonus in PERMANENT_BONUS_5_WONDERS.items():
        territory_id = state.wonder_territories.get(wonder_type)
        if territory_id is None or not (0 <= territory_id < len(state.territories)):
            continue
        territoire = state.territories[territory_id]
        if territoire.reinforcement_bonus != bonus:
            territoire.reinforcement_bonus = bonus


def get_apocalypse_income_bonus(state: GameState, player: int) -> int:
    """Les cent ecus du sceau, qui echappent a la division comme les mines."""
    territory_id = state.wonder_territories.get("apocalypse_seal")
    if territory_id is None or not (0 <= territory_id < len(state.territories)):
        return 0
    if state.territories[territory_id].owner != player:
        return 0
    return APOCALYPSE_TERRITORY_INCOME


def get_post_apocalypse_mine_income(state: GameState, player: int) -> int:
    """Les cent ecus du Gouffre de Diamant, une mine que rien n'epuise.

    Comme les mines de minerais precieux dont il prend la suite, son revenu
    est un montant fixe : il echappe a la division de l'age de tenebres, et
    il suit le territoire — le prendre, c'est le prendre.
    """
    territory_id = state.wonder_territories.get("diamond_chasm")
    if territory_id is None or not (0 <= territory_id < len(state.territories)):
        return 0
    if state.territories[territory_id].owner != player:
        return 0
    return POST_APOCALYPSE_MINE_INCOME


def find_ai_wonder_integration_candidates(state: GameState, integrator: int) -> List[int]:
    """Les IA qui touchent l'empire de l'integrateur, et elles seules.

    Le voisinage garde la Chancellerie honnete : elle agrandit un empire de
    proche en proche, elle ne telepporte pas des enclaves a l'autre bout de
    la carte. L'ONU, les humains et l'integrateur lui-meme sont hors jeu.

    Les Cites commercantes aussi : ce sont des IA au sens du code, mais pas
    des joueurs IA comme les autres. Aucune chancellerie ne les fusionne,
    jamais — ni celle de Vorlan, ni le Conclave de Thyr.
    """
    voisines: Set[int] = set()
    for terr in state.territories:
        if terr.owner != integrator:
            continue
        for neighbor_id in terr.neighbors:
            autre = state.territories[neighbor_id].owner
            if autre < 0 or autre == integrator:
                continue
            if is_onu_player(state, autre) or not is_ai_player(state, autre):
                continue
            if is_commercial_city_player(state, autre):
                continue
            # Regle dictee : un paradis fiscal ne s'absorbe pas, il se
            # conquiert.
            if is_tax_haven_protected_player(state, autre):
                continue
            voisines.add(autre)
    return sorted(voisines)


def count_ai_players_on_map(state: GameState) -> int:
    """Combien de joueurs IA tiennent encore de la terre.

    Les Cites commercantes n'en sont pas, comme partout ailleurs dans les
    chancelleries : ce sont des IA au sens du code, pas des joueurs IA. Ni
    l'ONU, que ``is_ai_player`` ecarte deja.
    """
    return sum(
        1 for player in get_active_players(state)
        if is_ai_player(state, player) and not is_commercial_city_player(state, player)
    )


def are_ai_integration_wonders_active(state: GameState) -> bool:
    """Les chancelleries integrent-elles encore quelque chose ?

    A deux joueurs IA sur la carte, non : l'integrateur et sa derniere
    semblable restent face a face, et il faudra la prendre au combat. Le
    reste des effets ne bouge pas — l'immunite du Conclave de Thyr continue
    de proteger son controleur.
    """
    return count_ai_players_on_map(state) >= AI_INTEGRATION_MIN_AI_PLAYERS


def get_ai_integration_weakness_key(state: GameState, player: int) -> Tuple[int, int, int]:
    """De quoi ranger les proies d'une chancellerie, la plus faible d'abord.

    La faiblesse se lit comme ailleurs dans le jeu (cf.
    ``find_ai_expedition_target``) : d'abord le nombre de regiments, puis la
    taille de l'empire, l'identifiant le plus bas departageant les egalites.
    """
    territoires = [terr for terr in state.territories if terr.owner == player]
    regiments = sum(max(0, int(terr.regiments)) for terr in territoires)
    return (regiments, len(territoires), player)


def maybe_integrate_ai_player_with_one_wonder(
    state: GameState, wonder_type: str, denominator: int, rng=random,
) -> Optional[str]:
    """Le tirage d'une chancellerie, une fois par tour de jeu.

    Une chance sur ``denominator`` d'absorber une IA voisine : ses
    territoires et leurs garnisons changent de main d'un bloc, elle
    disparait de la partie faute de terres. Ses ecus et sa science ne se
    transmettent pas — ils s'evanouissent avec elle.

    La proie n'est pas tiree au sort : entre plusieurs voisines, c'est
    toujours la plus faible qui est integree.

    Rien n'est tire tant que la merveille n'est pas batie, tenue par une IA
    dont l'effet joue vraiment, et qu'une IA ne la touche pas : une partie
    sans chancellerie deroule exactement le meme hasard qu'avant.

    Rien n'est tire non plus quand il ne reste que deux joueurs IA sur la
    carte : les chancelleries s'arretent la (cf.
    ``are_ai_integration_wonders_active``).
    """
    integrator = get_ai_integration_wonder_controller(state, wonder_type)
    if integrator is None:
        return None
    if not are_ai_integration_wonders_active(state):
        return None
    candidates = find_ai_wonder_integration_candidates(state, integrator)
    if not candidates:
        return None
    if rng.randint(1, denominator) != 1:
        return None
    # Pas de proie au hasard : la chancellerie prend toujours la plus faible
    # de ses voisines (cf. ``get_ai_integration_weakness_key``).
    absorbee = min(
        candidates, key=lambda joueur: get_ai_integration_weakness_key(state, joueur),
    )
    territoires = [terr for terr in state.territories if terr.owner == absorbee]
    if not territoires:
        return None
    regiments = sum(max(0, int(terr.regiments)) for terr in territoires)
    for terr in territoires:
        terr.owner = integrator
    refresh_eliminated_human_players(state)
    message = (
        f"Tour {state.turn}: la {get_wonder_name(wonder_type)} integre J{absorbee + 1} "
        f"a J{integrator + 1} : {len(territoires)} territoire(s) et {regiments} regiment(s) "
        f"changent de main, J{absorbee + 1} disparait de la carte."
    )
    record_major_event(state, message)
    return message


def maybe_integrate_ai_player_with_wonder(state: GameState, rng=random) -> Optional[str]:
    """Les tirages des deux chancelleries, dans l'ordre de leur arrivee.

    La Chancellerie de Vorlan tire une fois sur cinq, le Conclave de Thyr
    une fois sur dix. Un meme controleur ne tire jamais deux fois : le
    Conclave est muet entre les mains de qui tient deja la Chancellerie
    (cf. ``get_ai_integration_wonder_controller``). Entre deux mains
    differentes, les deux tirages ont bien lieu, et le message les joint.
    """
    messages = [
        message for message in (
            maybe_integrate_ai_player_with_one_wonder(state, wonder_type, denominator, rng)
            for wonder_type, denominator in AI_INTEGRATION_WONDERS
        )
        if message
    ]
    if not messages:
        return None
    return " | ".join(messages)


# ----------------------------------------------------------------------
# ONU : apparitions, liberations, integrations
# ----------------------------------------------------------------------

def get_onu_spawn_denominator(state: GameState) -> int:
    return 7 if state.difficulty_level == "gouvernement_mondial" else 10


def get_onu_release_denominator(state: GameState) -> int:
    return 10 if state.difficulty_level == "gouvernement_mondial" else 15


def get_submitted_territory_overlord(state: GameState, territory_id: int) -> Optional[int]:
    overlord = state.submitted_territory_overlords.get(territory_id)
    if overlord is None or overlord < 0 or overlord >= state.num_players:
        return None
    return overlord


def convert_territory_to_sanctuary(state: GameState, territory_id: int, regiments: Optional[int] = None) -> bool:
    if not (0 <= territory_id < len(state.territories)):
        return False
    if (
        territory_id in state.golden_territory_ids
        or is_commercial_city_territory(state, territory_id)
        or is_regular_capital_territory(state, territory_id)
        # Regle dictee : l'ONU ne raye pas un joueur de la carte.
        or is_player_last_territory(state, territory_id)
        # Ni ne fige le territoire d'un joueur en paradis fiscal.
        or is_tax_haven_protected_territory(state, territory_id)
    ):
        return False
    terr = state.territories[territory_id]
    terr.owner = state.onu_player_id
    terr.regiments = regiments if regiments is not None else max(1, terr.regiments)
    terr.reinforcement_bonus = 1
    state.sanctuary_territory_ids.add(territory_id)
    state.submitted_territory_ids.discard(territory_id)
    state.submitted_territory_overlords.pop(territory_id, None)
    state.submitted_territory_created_turns.pop(territory_id, None)
    state.ultra_super_territory_ids.discard(territory_id)
    state.super_territory_ids.discard(territory_id)
    return True


def maybe_spawn_random_sanctuary_territory(state: GameState, rng=random) -> Optional[str]:
    """Un territoire ordinaire peut devenir territoire ONU."""
    if rng.randint(1, get_onu_spawn_denominator(state)) != 1:
        return None
    tax_haven_capitals = get_all_tax_haven_capital_ids(state)
    forbidden = (
        set(state.sanctuary_territory_ids)
        | set(state.ultra_super_territory_ids)
        | set(state.golden_territory_ids)
        | set(state.precious_mineral_mine_ids)
        | {terr.id for terr in state.territories if terr.reinforcement_bonus >= 3}
        | tax_haven_capitals
        | {terr.id for terr in state.territories if is_commercial_city_player(state, terr.owner)}
        | set(state.player_capital_ids.values())
    )
    candidates = [terr for terr in state.territories if terr.owner >= 0 and terr.id not in forbidden]
    if not candidates:
        return None
    terr = rng.choice(candidates)
    previous_owner = terr.owner
    previous_regiments = terr.regiments
    convert_territory_to_sanctuary(state, terr.id, regiments=previous_regiments)
    refresh_eliminated_human_players(state)
    return f"Tour {state.turn}: intervention de l'ONU. {terr.name} quitte J{previous_owner + 1} et devient territoire ONU fige."


def maybe_release_random_sanctuary_territory(state: GameState, rng=random) -> Optional[str]:
    """Un territoire ONU peut redevenir un territoire ordinaire d'un joueur actif."""
    if rng.randint(1, get_onu_release_denominator(state)) != 1:
        return None
    sanctuary_ids = [
        tid for tid in state.sanctuary_territory_ids
        if 0 <= tid < len(state.territories) and not is_submitted_territory(state, tid)
    ]
    if not sanctuary_ids:
        return None
    active_players = [player for player in get_active_players(state) if not is_commercial_city_player(state, player)]
    if not active_players:
        return None

    territory_id = rng.choice(sanctuary_ids)
    terr = state.territories[territory_id]
    new_owner = rng.choice(active_players)
    state.sanctuary_territory_ids.discard(territory_id)
    terr.owner = new_owner
    terr.reinforcement_bonus = 1
    terr.regiments = max(1, terr.regiments)

    refresh_eliminated_human_players(state)
    return f"Tour {state.turn}: retrait de l'ONU. {terr.name} devient un territoire ordinaire de J{new_owner + 1}."


def integrate_due_submitted_territories(state: GameState) -> List[str]:
    """Integre les territoires soumis aux nations apres vingt tours consecutifs."""
    sanitize_submitted_territories(state)
    messages: List[str] = []
    for territory_id in sorted(list(state.submitted_territory_ids)):
        if not (0 <= territory_id < len(state.territories)):
            continue
        overlord = get_submitted_territory_overlord(state, territory_id)
        if overlord is None or overlord not in state.nation_players:
            # Le compteur reste valable uniquement tant que le suzerain est
            # toujours une nation, qu'elle soit humaine ou IA.
            state.submitted_territory_created_turns[territory_id] = state.turn
            continue
        created_turn = state.submitted_territory_created_turns.get(territory_id, state.turn)
        if state.turn - created_turn < SUBMITTED_TERRITORY_INTEGRATION_DELAY_TURNS:
            continue

        terr = state.territories[territory_id]
        state.sanctuary_territory_ids.discard(territory_id)
        state.submitted_territory_ids.discard(territory_id)
        state.submitted_territory_overlords.pop(territory_id, None)
        state.submitted_territory_created_turns.pop(territory_id, None)
        terr.owner = overlord
        terr.reinforcement_bonus = 1
        terr.regiments = max(1, terr.regiments)
        state.integrated_submitted_territories.setdefault(overlord, set()).add(territory_id)

        messages.append(
            f"Tour {state.turn}: {terr.name}, soumis depuis vingt tours consecutifs, "
            f"est integre a la nation J{overlord + 1}."
        )
    if messages:
        refresh_eliminated_human_players(state)
    return messages


def maybe_release_unstable_submitted_territories(state: GameState, rng=random) -> List[str]:
    """Chaque territoire soumis peut perdre son statut independamment (1 sur 40)."""
    sanitize_submitted_territories(state)
    submitted_ids = sorted(
        tid for tid in state.submitted_territory_ids
        if 0 <= tid < len(state.territories)
    )
    if not submitted_ids:
        return []

    active_players = [player for player in get_active_players(state) if not is_commercial_city_player(state, player)]
    if not active_players:
        return []

    messages: List[str] = []
    for territory_id in submitted_ids:
        if rng.randint(1, SUBMITTED_TERRITORY_INSTABILITY_DENOMINATOR) != 1:
            continue
        terr = state.territories[territory_id]
        previous_overlord = get_submitted_territory_overlord(state, territory_id)
        ai_recipients = [player for player in active_players if is_ai_player(state, player)]
        new_owner = rng.choice(ai_recipients or active_players)

        state.sanctuary_territory_ids.discard(territory_id)
        state.submitted_territory_ids.discard(territory_id)
        state.submitted_territory_overlords.pop(territory_id, None)
        state.submitted_territory_created_turns.pop(territory_id, None)
        terr.owner = new_owner
        terr.reinforcement_bonus = 1
        terr.regiments = max(1, terr.regiments)

        if previous_overlord is not None:
            messages.append(
                f"Tour {state.turn}: instabilite du territoire soumis. {terr.name} cesse d'etre soumis a J{previous_overlord + 1} "
                f"et devient un territoire ordinaire de J{new_owner + 1}."
            )
        else:
            messages.append(
                f"Tour {state.turn}: instabilite du territoire soumis. {terr.name} devient un territoire ordinaire de J{new_owner + 1}."
            )

    if messages:
        refresh_eliminated_human_players(state)
    return messages


# ----------------------------------------------------------------------
# Sedition, chaos et evenements d'empire
# ----------------------------------------------------------------------

def calculate_sedition_chance_points(state: GameState, territory: Territory) -> int:
    if territory.owner in state.nation_players or is_commercial_city_player(state, territory.owner):
        return 0
    if is_active_regular_capital(state, territory.id) or has_university(state, territory.id):
        return 0
    if is_protected_from_revolt_by_national_religion(state, territory.id):
        return 0
    regiments = max(0, int(territory.regiments))
    return min(SEDITION_DENOMINATOR, regiments * regiments)


def get_random_ai_recipient_for_sedition(state: GameState, previous_owner: int, rng=random) -> int:
    candidates = [
        player for player in get_active_players(state)
        if player != previous_owner and is_ai_player(state, player) and not is_commercial_city_player(state, player)
    ]
    if candidates:
        return rng.choice(candidates)

    new_player = state.num_players
    state.num_players += 1
    state.base_ai_players.add(new_player)
    assign_ai_personality_to_player(state, new_player, None, rng)
    ensure_player_economy(state, new_player)
    bind_eternal_ally_if_possible(state, new_player)
    return new_player


def maybe_trigger_sedition_at_end_of_turn(state: GameState, rng=random) -> Optional[str]:
    tax_haven_capitals = get_all_tax_haven_capital_ids(state)
    seditions: List[Tuple[str, int, int]] = []
    # Regle dictee : la sedition ne raye personne de la carte. Le compte
    # se tient au fil du passage, pour qu'un joueur a trois territoires
    # n'en perde pas trois dans le meme tour.
    restants = {
        player: count_player_territories_fast(state, player)
        for player in get_active_players(state)
    }

    for terr in state.territories:
        if terr.owner < 0 or is_sanctuary_territory(state, terr.id) or terr.owner == state.onu_player_id:
            continue
        if is_commercial_city_player(state, terr.owner):
            continue
        if terr.id in tax_haven_capitals:
            continue
        # Regle dictee : aucun territoire d'un paradis fiscal ne fait
        # sedition, pas seulement sa ville x10.
        if is_tax_haven_protected_player(state, terr.owner):
            continue
        if restants.get(terr.owner, 0) <= 1:
            continue

        chance_points = calculate_sedition_chance_points(state, terr)
        if chance_points <= 0:
            continue
        if rng.randint(1, SEDITION_DENOMINATOR) > chance_points:
            continue

        previous_owner = terr.owner
        new_owner = get_random_ai_recipient_for_sedition(state, previous_owner, rng)
        terr.owner = new_owner
        # Seules les pertes comptent : un territoire recu pendant la
        # sedition ne rend pas son nouveau maitre plus vulnerable dans le
        # meme passage.
        restants[previous_owner] = restants.get(previous_owner, 1) - 1
        seditions.append((terr.name, previous_owner, new_owner))

    if not seditions:
        return None

    refresh_last_stand_bonus_state(state)
    enforce_last_stand_bonus_limits(state)
    for _name, previous_owner, _new_owner in seditions:
        if previous_owner >= 0 and not any(t.owner == previous_owner for t in state.territories):
            mark_eliminated_player_if_human(state, previous_owner)
    refresh_eliminated_human_players(state)

    details = ", ".join(
        f"{name}: J{previous_owner + 1} -> J{new_owner + 1}"
        for name, previous_owner, new_owner in seditions[:5]
    )
    if len(seditions) > 5:
        details += ", ..."
    plural = "s" if len(seditions) > 1 else ""
    message = f"Fin du tour {state.turn}: sedition. {len(seditions)} territoire{plural} change{plural} de camp ({details})."
    record_major_event(state, message)
    return message


def maybe_trigger_chaos_event(state: GameState, rng=random) -> Optional[str]:
    if state.difficulty_level != "chaos" or state.turn % 10 == 0:
        return None
    if rng.randint(1, 20) != 1:
        return None

    message = build_global_chaos_event_message(state, rng)
    if message is None:
        return None
    record_major_event(state, message)
    return message


def maybe_trigger_empire_event(state: GameState, rng=random) -> List[str]:
    """Evenements globaux de debut de tour ; retourne les messages a afficher."""
    if state.last_empire_event_turn == state.turn:
        return []

    state.last_empire_event_turn = state.turn
    state.turn_phase = "attack"
    shown_messages: List[str] = []

    turn_event_messages = []
    spawned_onu_message = maybe_spawn_random_sanctuary_territory(state, rng)
    if spawned_onu_message:
        turn_event_messages.append(spawned_onu_message)
    turn_event_messages.extend(integrate_due_submitted_territories(state))
    turn_event_messages.extend(maybe_release_unstable_submitted_territories(state, rng))
    # integrate_due_vassals : mecanique abandonnee, toujours vide.
    released_onu_message = maybe_release_random_sanctuary_territory(state, rng)
    if released_onu_message:
        turn_event_messages.append(released_onu_message)
    if turn_event_messages:
        combined_event_message = " | ".join(turn_event_messages)
        record_major_event(state, combined_event_message)
        shown_messages.append(combined_event_message)

    if state.turn < 10:
        chaos_message = maybe_trigger_chaos_event(state, rng)
        if chaos_message:
            shown_messages.append(chaos_message)
        return shown_messages

    # Version simplifiee : les revolutions generales sont ecartees, les tours
    # multiples de 40 tombent donc dans la branche trahison/revolte ci-dessous.
    if state.turn % 40 == 0 and not is_simple_mode(state):
        active_players = get_active_players(state)
        if not active_players:
            return shown_messages

        revolution_type = rng.choice(["separate_rebels", "single_rebel_bloc"])
        split_count = 0
        skipped_players: List[int] = []
        summary_parts: List[str] = []
        pending_transfers: List[Tuple[int, int, List[Territory]]] = []

        for player in active_players:
            if (
                player in state.nation_players
                or is_commercial_city_player(state, player)
                or is_player_immune_to_revolt_by_wonder(state, player)
                # Regle dictee : le paradis fiscal ne se revolte pas.
                or is_tax_haven_protected_player(state, player)
            ):
                skipped_players.append(player)
                continue
            owned = [terr for terr in state.territories if terr.owner == player]
            if len(owned) < 3:
                skipped_players.append(player)
                continue

            lost_count = calculate_cultural_revolution_loss_count(state, player, len(owned))
            if lost_count <= 0:
                skipped_players.append(player)
                continue

            territories_to_split = choose_owned_contiguous_block(
                state, player, lost_count, rng, exclude_religion_protected=True,
            )
            if not territories_to_split:
                skipped_players.append(player)
                continue
            lost_count = len(territories_to_split)

            pending_transfers.append((player, lost_count, territories_to_split))

        if not pending_transfers:
            event_message = f"Tour {state.turn}: aucune revolution possible, tous les empires restants sont trop petits ou immunises."
            record_major_event(state, event_message)
            shown_messages.append(event_message)
            return shown_messages

        if revolution_type == "single_rebel_bloc":
            new_player, returning_human = allocate_rebel_player(state, rng)
            total_lost = 0
            for player, lost_count, territories_to_split in pending_transfers:
                for terr in territories_to_split:
                    terr.owner = new_player
                total_lost += len(territories_to_split)
                summary_parts.append(f"J{player + 1} perd {lost_count}")
            split_count = len(pending_transfers)
            comeback_label = "nouveau joueur IA"
            revolution_label = (
                f"revolution generale centralisee. Tous les territoires separes passent a J{new_player + 1} "
                f"({comeback_label}, {total_lost} territoire(s)). "
            )
        else:
            for player, lost_count, territories_to_split in pending_transfers:
                new_player, returning_human = allocate_rebel_player(state, rng)
                for terr in territories_to_split:
                    terr.owner = new_player
                split_count += 1
                comeback_label = " IA"
                summary_parts.append(
                    f"J{player + 1} -> J{new_player + 1}{comeback_label} ({lost_count} territoire(s))"
                )
            revolution_label = "revolution generale des empires. "

        refresh_eliminated_human_players(state)

        skipped_text = ""
        if skipped_players:
            skipped_labels = ", ".join(f"J{player + 1}" for player in skipped_players)
            skipped_text = f" Empires non touches: {skipped_labels}."

        event_message = f"Tour {state.turn}: {revolution_label}" + " | ".join(summary_parts) + skipped_text
        record_major_event(state, event_message)
        shown_messages.append(event_message)
        return shown_messages

    if state.turn % 10 != 0:
        chaos_message = maybe_trigger_chaos_event(state, rng)
        if chaos_message:
            shown_messages.append(chaos_message)
        return shown_messages

    active_players = [
        player
        for player in get_active_players(state)
        if player not in state.nation_players
        and not is_commercial_city_player(state, player)
        # Le Conclave de Thyr : son controleur IA n'est jamais la cible.
        and not is_player_immune_to_revolt_by_wonder(state, player)
        # Regle dictee : ni revolte ni trahison chez un paradis fiscal.
        and not is_tax_haven_protected_player(state, player)
    ]
    if not active_players:
        event_message = f"Tour {state.turn}: aucun evenement d'empire, aucun joueur actif non immunise."
        record_major_event(state, event_message)
        shown_messages.append(event_message)
        return shown_messages

    territory_counts = {player: sum(1 for terr in state.territories if terr.owner == player) for player in active_players}
    max_count = max(territory_counts.values())
    leaders = [player for player, count in territory_counts.items() if count == max_count]
    target_player = rng.choice(leaders)
    owned = [terr for terr in state.territories if terr.owner == target_player]

    default_lost_count = min(5, len(owned))
    lost_count = calculate_cultural_revolt_or_betrayal_loss_count(state, target_player, default_lost_count)
    if lost_count <= 0:
        event_message = f"Tour {state.turn}: evenement d'empire neutralise pour J{target_player + 1}{get_culture_protection_suffix(state, target_player)}."
        record_major_event(state, event_message)
        shown_messages.append(event_message)
        return shown_messages

    # Sans les revolutions des tours multiples de 40, l'alternance
    # trahison/revolte ne doit plus les decompter.
    if is_simple_mode(state):
        empire_event_index = state.turn // 10
    else:
        empire_event_index = state.turn // 10 - state.turn // 40
    is_betrayal = empire_event_index % 2 == 0
    # Version simplifiee : les forteresses ne se revoltent ni ne trahissent.
    territories_to_transfer = choose_owned_contiguous_block(
        state, target_player, lost_count, rng, exclude_fortresses=True,
        exclude_religion_protected=True,
    )
    if not territories_to_transfer:
        hors = "hors capitale et forteresse" if is_simple_mode(state) else "hors capitale"
        event_message = f"Tour {state.turn}: evenement d'empire impossible pour J{target_player + 1}, aucune cible valide {hors}."
        record_major_event(state, event_message)
        shown_messages.append(event_message)
        return shown_messages
    lost_count = len(territories_to_transfer)

    if is_betrayal:
        eligible_receivers = [
            player for player, count in territory_counts.items()
            if player != target_player and not is_commercial_city_player(state, player)
        ]
        if not eligible_receivers:
            event_message = f"Tour {state.turn}: trahison impossible, aucun autre joueur ne peut recuperer les territoires de J{target_player + 1}."
            record_major_event(state, event_message)
            shown_messages.append(event_message)
            return shown_messages

        min_count = min(territory_counts[player] for player in eligible_receivers)
        weakest_players = [player for player in eligible_receivers if territory_counts[player] == min_count]
        beneficiary_player = rng.choice(weakest_players)

        for terr in territories_to_transfer:
            terr.owner = beneficiary_player

        refresh_eliminated_human_players(state)
        event_message = f"Tour {state.turn}: trahison. J{target_player + 1} perd {lost_count} territoire(s) au profit de J{beneficiary_player + 1}{get_culture_protection_suffix(state, target_player)}."
        record_major_event(state, event_message)
        shown_messages.append(event_message)
        return shown_messages

    new_player, returning_human = allocate_rebel_player(state, rng)

    for terr in territories_to_transfer:
        terr.owner = new_player

    refresh_eliminated_human_players(state)
    comeback_text = " Nouveau joueur controle par l'ordinateur."
    event_message = f"Tour {state.turn}: revolte chez J{target_player + 1}. {lost_count} territoire(s) rebelle(s) passent sous le controle de J{new_player + 1}{get_culture_protection_suffix(state, target_player)}." + comeback_text
    record_major_event(state, event_message)
    shown_messages.append(event_message)
    return shown_messages


# ----------------------------------------------------------------------
# Debut de tour : bastions, mobilisations, alliances IA
# ----------------------------------------------------------------------

def activate_last_stand_bonus_if_needed(state: GameState, player: int) -> Optional[str]:
    # Version simplifiee : le bonus de dernier bastion est un paradis fiscal
    # (revenu x10) double d'une forteresse gratuite — les deux sont ecartes.
    if is_simple_mode(state):
        return None
    if player < 0 or is_onu_player(state, player) or is_commercial_city_player(state, player):
        return None
    owned = [terr for terr in state.territories if terr.owner == player]
    if len(owned) != 1:
        refresh_last_stand_bonus_state(state)
        return None
    terr = owned[0]
    was_active = player in state.last_stand_bonus_players and terr.id in get_player_tax_haven_capital_ids(state, player)
    add_tax_haven_capital(state, player, terr.id)
    if terr.id not in state.fortress_territory_ids:
        state.fortress_territory_ids.add(terr.id)
        state.fortress_capture_counts[terr.id] = 0
        return f"Dernier bastion: forteresse et revenu x10 actives sur {terr.name}."
    if not was_active:
        return f"Dernier bastion: revenu x10 actif sur {terr.name}."
    return None


def get_ai_mobilization_frontier_territories(state: GameState, player: int) -> List[Territory]:
    return [
        terr for terr in state.territories
        if terr.owner == player
        and any(
            state.territories[neighbor_id].owner != player
            for neighbor_id in terr.neighbors
        )
    ]


def maybe_trigger_ai_mobilization(state: GameState, player: int, rng=random) -> Optional[str]:
    if not is_ai_player(state, player):
        return None
    if player in state.nation_players:
        return None
    if rng.randint(1, AI_MOBILIZATION_DENOMINATOR) != 1:
        return None

    owned = [terr for terr in state.territories if terr.owner == player]
    if not owned:
        return None

    frontier_candidates = get_ai_mobilization_frontier_territories(state, player)
    if not frontier_candidates:
        return None

    target = rng.choice(frontier_candidates)
    total_regiments = sum(max(0, terr.regiments) for terr in owned)
    minimum_garrisons = max(0, len(owned) - 1)

    for terr in owned:
        terr.regiments = 1
    target.regiments = max(1, total_regiments - minimum_garrisons)

    moved_regiments = max(0, target.regiments - 1)
    return (
        f"Mobilisation generale de J{player + 1}: {moved_regiments} regiment(s) concentre(s) "
        f"sur {target.name}, territoire frontalier. Les autres territoires gardent 1 regiment."
    )


def maybe_trigger_random_ai_alliance(state: GameState, player: int, rng=random) -> Optional[str]:
    if not is_ai_player(state, player) or player not in state.nation_players:
        return None

    cleanup_expired_alliances(state)
    if rng.randint(1, AI_NATION_ALLIANCE_DENOMINATOR) != 1:
        return None

    active_players = get_active_players(state)
    candidates = [
        candidate
        for candidate in active_players
        if candidate != player
        and is_ai_player(state, candidate)
        and not is_onu_player(state, candidate)
        and not is_ai_alliance_active(state, player, candidate)
    ]

    # Le Palais du Pacte d'Or reserve la Cite commercante a son unique allie.
    if "golden_pact_palace" in state.wonder_territories:
        candidates = [candidate for candidate in candidates if not is_commercial_city_player(state, candidate)]

    if not candidates:
        return None

    ally = rng.choice(candidates)
    key = normalize_ai_alliance_key(player, ally)
    expires_turn = state.turn + ALLIANCE_DURATION_TURNS
    state.active_ai_alliances[key] = expires_turn
    state.ai_alliance_start_turns[key] = state.turn
    message = (
        f"Alliance IA conclue entre la nation J{player + 1} et J{ally + 1} "
        f"jusqu'au tour {expires_turn}."
    )
    record_major_event(state, message)
    return message


# ----------------------------------------------------------------------
# IA economique (achats de fin de tour)
# ----------------------------------------------------------------------

def find_player_nation_development_component(state: GameState, player: int, rng=random) -> Optional[List[int]]:
    if player < 0 or is_onu_player(state, player):
        return None
    candidates = [
        component for component in get_owned_components(state, player)
        if len(component) >= NATION_MIN_TERRITORIES
    ]
    if not candidates:
        return None
    capital_id = (
        get_commercial_city_capital_id(state, player)
        if is_commercial_city_player(state, player)
        else get_active_regular_capital_id_for_player(state, player)
    )
    return max(
        candidates,
        key=lambda component: (
            count_component_nation_structure_kinds(state, component),
            1 if capital_id in component else 0,
            len(component),
            rng.random(),
        ),
    )


def count_component_nation_structure_kinds(state: GameState, territory_ids: List[int]) -> int:
    territory_set = set(territory_ids)
    score = 0
    if state.fortress_territory_ids & territory_set:
        score += 1
    if state.factory_territory_ids & territory_set:
        score += 1
    if state.port_territory_ids & territory_set:
        score += 1
    if state.airport_territory_ids & territory_set:
        score += 1
    if state.temple_territory_ids & territory_set:
        score += 1
    if any(get_cultural_center_count(state, tid) > 0 for tid in territory_set):
        score += 1
    if state.university_territory_ids & territory_set:
        score += 1
    return score


def get_component_industrial_types(state: GameState, territory_ids: List[int]) -> Set[str]:
    territory_set = set(territory_ids)
    types: Set[str] = set()
    for structure_type, structure_ids in (
        ("factory", state.factory_territory_ids),
        ("airport", state.airport_territory_ids),
        ("port", state.port_territory_ids),
    ):
        if structure_ids & territory_set:
            types.add(structure_type)
    return types


def get_missing_component_industrial_types(state: GameState, territory_ids: List[int], rng=random) -> List[str]:
    existing = get_component_industrial_types(state, territory_ids)
    missing = [structure_type for structure_type in ("factory", "airport", "port") if structure_type not in existing]
    rng.shuffle(missing)
    return missing


def component_has_temple(state: GameState, territory_ids: List[int]) -> bool:
    return bool(state.temple_territory_ids & set(territory_ids))


def component_has_cultural_center(state: GameState, territory_ids: List[int]) -> bool:
    return any(get_cultural_center_count(state, tid) > 0 for tid in territory_ids)


def component_has_university(state: GameState, territory_ids: List[int]) -> bool:
    return bool(state.university_territory_ids & set(territory_ids))


def get_player_industrial_types(state: GameState, player: int) -> Set[str]:
    owned_ids = {terr.id for terr in state.territories if terr.owner == player}
    types: Set[str] = set()
    for structure_type, territory_ids in (
        ("factory", state.factory_territory_ids),
        ("airport", state.airport_territory_ids),
        ("port", state.port_territory_ids),
    ):
        if territory_ids & owned_ids:
            types.add(structure_type)
    return types


def get_missing_player_industrial_types(state: GameState, player: int, rng=random) -> List[str]:
    existing = get_player_industrial_types(state, player)
    missing = [structure_type for structure_type in ("factory", "airport", "port") if structure_type not in existing]
    rng.shuffle(missing)
    return missing


def get_connected_landmass_ids(state: GameState, territory_id: int) -> List[int]:
    """Les territoires atteignables depuis celui-ci par voie terrestre.

    Suit l'adjacence des territoires — ponts et liaisons terrestres compris,
    exactement comme les blocs nationaux de ``get_owned_components`` — sans
    tenir compte des proprietaires : c'est la masse de terre accessible, pas
    l'empire. Une ile sans pont ne renvoie qu'elle-meme.
    """
    if not (0 <= territory_id < len(state.territories)):
        return []
    seen = {territory_id}
    stack = [territory_id]
    while stack:
        current = stack.pop()
        for neighbor_id in state.territories[current].neighbors:
            if neighbor_id not in seen and 0 <= neighbor_id < len(state.territories):
                seen.add(neighbor_id)
                stack.append(neighbor_id)
    return sorted(seen)


def is_isolated_island_territory(state: GameState, territory_id: int) -> bool:
    """Ce territoire est-il sur une ile trop petite pour porter une nation ?

    Moins de ``AI_MAINLAND_MIN_TERRITORIES`` territoires accessibles : meme
    en conquerant toute l'ile, le bloc d'un seul tenant exige par le statut
    de nation ne pourra jamais y etre atteint.
    """
    landmass = get_connected_landmass_ids(state, territory_id)
    return bool(landmass) and len(landmass) < AI_MAINLAND_MIN_TERRITORIES


def get_ai_mainland_capital_candidates(state: GameState, player: int) -> List[Territory]:
    """Les territoires du joueur situes sur une masse de terre assez grande."""
    return [
        terr for terr in state.territories
        if terr.owner == player
        and not is_sanctuary_territory(state, terr.id)
        and not is_isolated_island_territory(state, terr.id)
    ]


def choose_ai_mainland_capital_target(
    state: GameState, player: int, rng=random,
) -> Optional[Territory]:
    """Ou une IA insulaire rapatrie sa capitale : meme choix que d'habitude
    (revenu, voisins, garnison), restreint au continent."""
    candidates = get_ai_mainland_capital_candidates(state, player)
    if not candidates:
        return None
    return max(candidates, key=lambda terr: (
        calculate_territory_income(state, terr), len(terr.neighbors), terr.regiments, rng.random(),
    ))


def ai_should_move_capital_to_mainland(state: GameState, player: int) -> bool:
    """Une IA doit-elle quitter son ile pour esperer devenir une nation ?

    Sa capitale est posee sur une ile isolee (cf.
    ``is_isolated_island_territory``) : elle demenage sur le continent des
    qu'elle y possede un territoire. Les nations deja formees ne bougent
    pas — notamment celles qui tiennent leur statut du Capitole d'Aurelia,
    qu'un demenagement leur ferait perdre.
    """
    if not is_ai_player(state, player) or is_onu_player(state, player):
        return False
    if is_potential_commercial_city_player(state, player):
        return False
    if player in state.nation_players:
        return False
    capital_id = get_active_regular_capital_id_for_player(state, player)
    if capital_id is None or not is_isolated_island_territory(state, capital_id):
        return False
    return bool(get_ai_mainland_capital_candidates(state, player))


def ai_needs_new_capital_as_nation(state: GameState, player: int) -> bool:
    if not is_ai_player(state, player):
        return False
    if is_commercial_city_player(state, player) or is_onu_player(state, player):
        return False
    if get_active_regular_capital_id_for_player(state, player) is not None:
        return False
    return (
        player in state.nation_players
        or player_has_nation_structures_but_needs_capital(state, player)
    )


def player_has_nation_structures_but_needs_capital(state: GameState, player: int) -> bool:
    return (
        find_player_nation_component(state, player, require_capital=False) is not None
        and find_player_nation_component(state, player, require_capital=True) is None
    )


def choose_ai_new_capital_target(state: GameState, player: int, rng=random) -> Optional[Territory]:
    owned = [
        terr for terr in state.territories
        if terr.owner == player and not is_sanctuary_territory(state, terr.id)
    ]
    if not owned:
        return None
    qualifying_component = find_player_nation_component(state, player, require_capital=False)
    if qualifying_component is not None:
        preferred = [terr for terr in owned if terr.id in qualifying_component]
        if preferred:
            owned = preferred
    return max(owned, key=lambda terr: (
        calculate_territory_income(state, terr), len(terr.neighbors), terr.regiments, rng.random(),
    ))


def change_ai_capital_without_ui(state: GameState, player: int, territory_id: int) -> None:
    if not (0 <= territory_id < len(state.territories)):
        return
    state.player_capital_ids[player] = territory_id
    state.sanctuary_territory_ids.discard(territory_id)
    sanitize_player_capitals(state)


def add_regular_ai_fortress(state: GameState, territory_id: int) -> None:
    if not (0 <= territory_id < len(state.territories)):
        return
    state.fortress_territory_ids.add(territory_id)
    state.fortress_capture_counts[territory_id] = 0


def add_commercial_city_fortress(state: GameState, territory_id: int) -> None:
    state.fortress_territory_ids.add(territory_id)
    state.fortress_capture_counts[territory_id] = 0


def choose_regular_ai_development_target(
    state: GameState, candidates: List[Territory], player: int, rng=random,
) -> Territory:
    candidate_ids = {terr.id for terr in candidates}
    nation_component = find_player_nation_development_component(state, player, rng)
    if nation_component is not None:
        nation_pool = [terr for terr in candidates if terr.id in nation_component]
        if nation_pool:
            candidates = nation_pool
            candidate_ids = {terr.id for terr in candidates}
    capital_id = get_active_regular_capital_id_for_player(state, player)
    if capital_id is not None and capital_id in candidate_ids:
        for terr in candidates:
            if terr.id == capital_id:
                return terr
    return max(candidates, key=lambda terr: (len(terr.neighbors), terr.regiments, rng.random()))


def choose_regular_ai_university_target(
    state: GameState, candidates: List[Territory], player: int, rng=random,
) -> Territory:
    nation_component = find_player_nation_development_component(state, player, rng)
    if nation_component is not None:
        nation_pool = [terr for terr in candidates if terr.id in nation_component]
        if nation_pool:
            candidates = nation_pool
    capital_id = get_active_regular_capital_id_for_player(state, player)
    non_capital_candidates = [terr for terr in candidates if terr.id != capital_id]
    pool = non_capital_candidates or candidates
    return max(pool, key=lambda terr: (len(terr.neighbors), terr.regiments, rng.random()))


def get_player_menace_score(
    state: GameState, player: int, threats: Optional[List[dict]] = None,
) -> int:
    """A quel point ce joueur est en train de gagner la partie.

    Un chiffre unique, croissant, qui melange l'emprise sur la carte (part
    des territoires, part du revenu) et l'avance vers une victoire non
    militaire (science, culture, religion, dores, lieux sacres). La
    progression vers une victoire pese lourd : un joueur a 90 % d'une
    condition est plus dangereux qu'un gros empire qui stagne.

    ``threats`` evite de recalculer ``get_victory_threats`` a chaque joueur
    quand on note toute la table d'un coup — c'est de loin le plus cher.

    L'ONU et les joueurs elimines valent zero. Le resultat n'a pas d'unite,
    il ne sert qu'a comparer les joueurs entre eux.
    """
    if player < 0 or is_onu_player(state, player):
        return 0
    owned = [terr for terr in state.territories if terr.owner == player]
    if not owned:
        return 0
    total = max(1, len(state.territories))
    territory_share = 100 * len(owned) // total

    all_income = sum(
        calculate_territory_income(state, terr)
        for terr in state.territories if terr.owner >= 0
    )
    own_income = sum(calculate_territory_income(state, terr) for terr in owned)
    income_share = 100 * own_income // all_income if all_income > 0 else 0

    if threats is None:
        threats = get_victory_threats(state, notice_ratio=0.0)
    best_progress = 0.0
    for threat in threats:
        if threat["joueur"] == player:
            best_progress = max(best_progress, float(threat["progression"]))

    # Les deux parts pesent une fois chacune, la course a la victoire deux
    # fois : c'est elle qui doit declencher la ruee sur le meneur.
    return territory_share + income_share + int(200 * min(1.0, best_progress))


def compute_ai_strategic_target(state: GameState, ai_player: int) -> Tuple[Optional[int], bool]:
    """(cible prioritaire, alerte de victoire) pour cette IA.

    Deux regimes. En temps normal, la cible est le joueur au plus fort
    score de menace parmi ceux qu'elle peut encore attaquer, et seulement
    s'il se detache vraiment (``AI_MENACE_LEAD_MARGIN``) : tant que
    personne ne prend le large, l'IA garde sa logique d'opportunite.

    Mais des qu'une victoire devient imminente — la meme alerte que celle
    affichee aux joueurs, ``get_imminent_victory_threats`` — la marge ne
    compte plus : le joueur qui touche au but devient la cible, et le
    second element du couple dit a l'IA de tout donner contre lui.
    """
    if not is_ai_player(state, ai_player):
        return None, False
    attaquables = [
        rival for rival in get_active_players(state)
        if rival != ai_player
        and rival >= 0
        and not is_onu_player(state, rival)
        and not is_attack_blocked_by_alliance(state, ai_player, rival)
    ]
    if not attaquables:
        return None, False

    threats = get_victory_threats(state, notice_ratio=0.0)
    urgences = {
        threat["joueur"]: threat["progression"]
        for threat in threats
        if threat["imminent"] and threat["joueur"] in attaquables
    }
    if urgences:
        return max(urgences, key=lambda rival: (urgences[rival], -rival)), True

    scores = {rival: get_player_menace_score(state, rival, threats) for rival in attaquables}
    leader = max(scores, key=lambda rival: (scores[rival], -rival))
    own_score = get_player_menace_score(state, ai_player, threats)
    rivals = [score for rival, score in scores.items() if rival != leader]
    reference = max([own_score, *rivals]) if rivals or own_score else 0
    if scores[leader] < reference + AI_MENACE_LEAD_MARGIN:
        return None, False
    return leader, False


def get_ai_strategic_target(state: GameState, ai_player: int) -> Tuple[Optional[int], bool]:
    """``compute_ai_strategic_target``, calcule une seule fois par tour.

    Le calcul balaie toute la carte pour tous les joueurs ; il etait
    refait a chaque passe d'attaque. L'IA arrete donc sa cible en debut de
    tour et s'y tient — ce qui est aussi plus juste strategiquement qu'une
    girouette qui changerait d'ennemi entre deux jets de des. Le cache est
    volatil : il ne part pas dans les sauvegardes.
    """
    cle = (state.turn, ai_player, state.current_player)
    memo = getattr(state, "_ai_strategic_target_memo", None)
    if memo is not None and memo[0] == cle:
        return memo[1]
    resultat = compute_ai_strategic_target(state, ai_player)
    try:
        state._ai_strategic_target_memo = (cle, resultat)
    except AttributeError:
        pass
    return resultat


def get_ai_priority_target(state: GameState, ai_player: int) -> Optional[int]:
    """Le joueur que cette IA devrait faire tomber en priorite."""
    return get_ai_strategic_target(state, ai_player)[0]


def is_ai_facing_victory_alert(state: GameState, ai_player: int) -> bool:
    """Un rival attaquable touche-t-il a la victoire ? (etat d'urgence)"""
    return get_ai_strategic_target(state, ai_player)[1]


def get_ai_war_chest_target(state: GameState, player: int) -> int:
    """Le magot qu'une IA met de cote au lieu de tout lever en mercenaires.

    Zero tant que cet argent dormirait pour rien : il faut la science du
    missile et un humain encore en jeu. Le montant vient de la doctrine
    (``AI_DOCTRINE_SETTINGS``) : deux tirs d'avance pour l'artificier, un
    seul pour les trois autres. Le reste du temps l'IA arme, comme avant.
    """
    if not is_ai_player(state, player) or is_onu_player(state, player):
        return 0
    if is_commercial_city_player(state, player) or is_colonized_player(state, player):
        return 0
    if not get_ai_doctrine_setting(state, player, "fires_missiles"):
        return 0
    if get_player_missile_tier(state, player) <= 0:
        return 0
    if not any(is_human_player_id(state, rival) for rival in get_active_players(state)):
        return 0
    return get_ai_doctrine_setting(state, player, "war_chest")


def get_ai_territory_threat(state: GameState, territory: Territory, player: int) -> int:
    """La pression ennemie qui pese sur un territoire.

    C'est la somme des regiments adverses masses juste a cote, une fois
    retires ceux qui ne peuvent pas frapper : l'ONU et les sanctuaires
    n'attaquent personne, et un allie non plus tant que le pacte tient.
    Zero signale un territoire de l'interieur, qu'aucun voisin ne menace.
    """
    threat = 0
    for neighbor_id in territory.neighbors:
        if not (0 <= neighbor_id < len(state.territories)):
            continue
        neighbor = state.territories[neighbor_id]
        if neighbor.owner == player or neighbor.owner < 0:
            continue
        if is_onu_player(state, neighbor.owner) or is_sanctuary_territory(state, neighbor.id):
            continue
        if is_attack_blocked_by_alliance(state, neighbor.owner, player):
            continue
        threat += max(0, neighbor.regiments)
    return threat


# Territoires cles d'une IA, par ordre d'importance (regle dictee le
# 02/12/2026) : la capitale, puis les territoires +3, +5 ou a mine de
# diamant, puis ceux qui portent une merveille.
AI_IMPORTANCE_CAPITAL = 3
AI_IMPORTANCE_RESOURCE = 2
AI_IMPORTANCE_WONDER = 1


def get_ai_territory_importance(state: GameState, territory_id: int, player: int) -> int:
    """0 pour un territoire ordinaire, sinon son rang (3 = capitale)."""
    if not (0 <= territory_id < len(state.territories)):
        return 0
    if is_player_own_capital(state, territory_id, player):
        return AI_IMPORTANCE_CAPITAL
    territory = state.territories[territory_id]
    wonder_type = get_wonder_type_at_territory(state, territory_id)
    if (
        territory.reinforcement_bonus in (3, 5)
        or territory_id in state.precious_mineral_mine_ids
        or wonder_type == "diamond_chasm"
    ):
        return AI_IMPORTANCE_RESOURCE
    if wonder_type is not None:
        return AI_IMPORTANCE_WONDER
    return 0


def get_ai_attack_force_threat(
    state: GameState, territory: Territory, player: int, exclude_ids=(),
) -> int:
    """Ce que les voisins hostiles peuvent reellement lancer contre ce territoire.

    Meme filtre que ``get_ai_territory_threat``, mais un territoire ne peut
    engager que ses regiments moins celui qui reste en garnison : un voisin
    a un seul regiment ne menace rien. ``exclude_ids`` ecarte les voisins
    qu'on s'apprete a conquerir.
    """
    threat = 0
    for neighbor_id in territory.neighbors:
        if neighbor_id in exclude_ids or not (0 <= neighbor_id < len(state.territories)):
            continue
        neighbor = state.territories[neighbor_id]
        if neighbor.owner == player or neighbor.owner < 0:
            continue
        if is_onu_player(state, neighbor.owner) or is_sanctuary_territory(state, neighbor.id):
            continue
        if is_attack_blocked_by_alliance(state, neighbor.owner, player):
            continue
        threat += max(0, neighbor.regiments - 1)
    return threat


def get_ai_garrison_target(state: GameState, territory: Territory, player: int) -> int:
    """La garnison qu'une IA veut garder sur ce territoire.

    Un territoire cle doit depasser ce que ses voisins peuvent lancer contre
    lui ; un territoire ordinaire n'a besoin que de son regiment de garde.
    """
    if get_ai_territory_importance(state, territory.id, player) <= 0:
        return 1
    threat = get_ai_attack_force_threat(state, territory, player)
    return threat + 1 if threat > 0 else 1


def get_ai_garrison_deficit(state: GameState, territory: Territory, player: int) -> int:
    return max(0, get_ai_garrison_target(state, territory, player) - territory.regiments)


def add_regular_ai_mercenaries(state: GameState, owned: List[Territory], quantity: int, rng=random) -> None:
    """Repartit les mercenaires achetes la ou ils serviront.

    Les renforts vont aux territoires sous pression, un par un : a chaque
    placement la cible retenue est celle dont le deficit (regiments
    adverses voisins moins garnison) est le plus grand, si bien que la
    frontiere se rebouche par son point le plus faible. Une IA sans aucune
    frontiere chaude retombe sur le tirage au hasard d'origine.
    """
    active_owned = [
        terr for terr in owned
        if 0 <= terr.id < len(state.territories) and state.territories[terr.id].owner == terr.owner
    ]
    pool = active_owned or owned
    if not pool:
        return
    quantity = max(0, quantity)
    if quantity <= 0:
        return
    threats = {terr.id: get_ai_territory_threat(state, terr, terr.owner) for terr in pool}
    frontline = [terr for terr in pool if threats[terr.id] > 0]
    if not frontline:
        for _ in range(quantity):
            rng.choice(pool).regiments += 1
        return
    # Un depart tire une fois pour toutes : deux frontieres aussi menacees
    # l'une que l'autre ne se renforcent pas toujours dans le meme ordre.
    tiebreak = {terr.id: rng.random() for terr in frontline}
    # D'abord les territoires cles sous-garnis, dans l'ordre d'importance
    # (capitale, puis +3/+5/mine de diamant, puis merveille) : chacun est
    # remis au-dessus de ce que ses voisins peuvent lancer contre lui.
    importance = {
        terr.id: get_ai_territory_importance(state, terr.id, terr.owner) for terr in frontline
    }
    key_territories = [terr for terr in frontline if importance[terr.id] > 0]
    while quantity > 0 and key_territories:
        deficits = {
            terr.id: get_ai_garrison_deficit(state, terr, terr.owner) for terr in key_territories
        }
        exposed = [terr for terr in key_territories if deficits[terr.id] > 0]
        if not exposed:
            break
        target = max(exposed, key=lambda terr: (
            importance[terr.id], deficits[terr.id], tiebreak[terr.id],
        ))
        target.regiments += 1
        quantity -= 1
    for _ in range(quantity):
        target = max(frontline, key=lambda terr: (
            threats[terr.id] - terr.regiments, threats[terr.id], tiebreak[terr.id],
        ))
        target.regiments += 1


def get_ai_fortress_quota(
    territory_count: int, territories_per_fortress: int = AI_TERRITORIES_PER_FORTRESS,
) -> int:
    """Combien de forteresses une IA de cette taille se paie au total.

    La tranche vient de sa doctrine : le batisseur mure tous les trois
    territoires, le conquerant tous les huit.
    """
    return max(1, 1 + territory_count // max(1, territories_per_fortress))


def get_ai_player_fortress_quota(state: GameState, player: int, territory_count: int) -> int:
    return get_ai_fortress_quota(
        territory_count,
        get_ai_doctrine_setting(state, player, "territories_per_fortress"),
    )


def get_ai_development_reserve(state: GameState, player: int) -> int:
    """Ce qu'une IA garde pour ses mercenaires avant de batir du superflu."""
    return get_ai_doctrine_setting(state, player, "development_reserve")


def find_regular_ai_fortress_purchase(state: GameState, player: int, owned: List[Territory], rng=random):
    """Le premier mur d'une IA : la capitale, sinon son meilleur territoire.

    Priorite absolue, avant tout developpement — une IA sans forteresse
    perd ses renforts prioritaires et ses trois des en defense. Les murs
    suivants attendent ``find_regular_ai_extra_fortress_purchase``.
    """
    if any(terr.id in state.fortress_territory_ids for terr in owned):
        return None
    candidates = [terr for terr in owned if terr.id not in state.fortress_territory_ids]
    if not candidates:
        return None
    capital_id = get_active_regular_capital_id_for_player(state, player)
    if capital_id is not None:
        capital = state.territories[capital_id]
        if capital.owner == player and capital.id not in state.fortress_territory_ids:
            return FORTRESS_COST, lambda terr=capital: add_regular_ai_fortress(state, terr.id)
    target = choose_regular_ai_development_target(state, candidates, player, rng)
    return FORTRESS_COST, lambda terr=target: add_regular_ai_fortress(state, terr.id)


def find_regular_ai_extra_fortress_purchase(
    state: GameState, player: int, owned: List[Territory], rng=random,
):
    """Une forteresse de plus, sur la frontiere la plus mal tenue.

    Le premier mur debout, l'IA continue a fortifier tant qu'elle reste
    sous son quota (cf. ``get_ai_fortress_quota``), mais seulement sur un
    territoire reellement expose : l'interieur des terres, qu'aucun voisin
    ne peut attaquer, ne recoit rien. La depense se prend sur le superflu,
    ``AI_DEVELOPMENT_SURPLUS_RESERVE`` restant a la levee de mercenaires.
    """
    if not owned:
        return None
    built = sum(1 for terr in owned if terr.id in state.fortress_territory_ids)
    if built <= 0 or built >= get_ai_player_fortress_quota(state, player, len(owned)):
        return None
    if state.player_money.get(player, 0) < FORTRESS_COST + get_ai_development_reserve(state, player):
        return None
    candidates = [terr for terr in owned if terr.id not in state.fortress_territory_ids]
    threats = {terr.id: get_ai_territory_threat(state, terr, player) for terr in candidates}
    frontline = [terr for terr in candidates if threats[terr.id] > 0]
    if not frontline:
        return None
    target = max(frontline, key=lambda terr: (
        threats[terr.id] - terr.regiments, threats[terr.id], len(terr.neighbors), -terr.id,
    ))
    return FORTRESS_COST, lambda terr=target: add_regular_ai_fortress(state, terr.id)


def find_regular_ai_industrial_purchase(
    state: GameState,
    player: int,
    owned: List[Territory],
    preferred_missing_types: Optional[List[str]],
    rng=random,
):
    candidates = [terr for terr in owned if get_industrial_structure_count(state, terr.id) == 0]
    if not candidates:
        return None
    structure_types = list(preferred_missing_types) if preferred_missing_types else ["factory", "airport", "port"]
    if not structure_types:
        return None
    structure_type = rng.choice(structure_types)
    cost = {"factory": FACTORY_COST, "airport": AIRPORT_COST, "port": PORT_COST}[structure_type]
    target = choose_regular_ai_development_target(state, candidates, player, rng)
    return cost, lambda terr=target, structure_type=structure_type: add_industrial_structure(state, terr.id, structure_type)


def get_ai_industry_quota(state: GameState, player: int, territory_count: int) -> int:
    """Combien de territoires une IA equipe d'une usine, d'un aeroport ou d'un port."""
    return territory_count // max(1, get_ai_doctrine_setting(state, player, "territories_per_industry"))


def find_regular_ai_industrial_expansion(
    state: GameState, player: int, owned: List[Territory], rng=random,
):
    """Un amenagement industriel de plus, la ou il rapportera le plus.

    Un territoire n'en porte qu'un, et il double son revenu : l'IA equipe
    donc d'abord ses territoires les plus riches (capitale, carrefours), sur
    tout ce qu'elle controle et non plus sur son seul bloc national. Elle
    vise le type qui lui manque encore, sinon n'importe lequel. Paye sur le
    superflu, comme les autres chantiers.
    """
    if not owned:
        return None
    built = sum(1 for terr in owned if get_industrial_structure_count(state, terr.id) > 0)
    if built >= get_ai_industry_quota(state, player, len(owned)):
        return None
    if state.player_money.get(player, 0) < FACTORY_COST + get_ai_development_reserve(state, player):
        return None
    candidates = [
        terr for terr in owned
        if get_industrial_structure_count(state, terr.id) == 0
        and not is_sanctuary_territory(state, terr.id)
    ]
    if not candidates:
        return None
    structure_types = get_missing_player_industrial_types(state, player, rng) or ["factory", "airport", "port"]
    structure_type = rng.choice(structure_types)
    cost = {"factory": FACTORY_COST, "airport": AIRPORT_COST, "port": PORT_COST}[structure_type]
    target = max(candidates, key=lambda terr: (
        calculate_territory_income(state, terr), len(terr.neighbors), -terr.id,
    ))
    return cost, lambda terr=target, structure_type=structure_type: add_industrial_structure(state, terr.id, structure_type)


def get_ai_pending_construction_cost(
    state: GameState, player: int, development_owned: List[Territory], owned: List[Territory],
) -> int:
    """Le prix du chantier le moins cher qu'une IA a encore devant elle.

    Memes quotas que ``find_regular_ai_surplus_development``, sans regarder
    la caisse : zero quand il n'y a plus rien a batir.
    """
    costs = []
    industry_candidates = [
        terr for terr in owned
        if get_industrial_structure_count(state, terr.id) == 0
        and not is_sanctuary_territory(state, terr.id)
    ]
    industry_built = len(owned) - sum(1 for terr in owned if get_industrial_structure_count(state, terr.id) == 0)
    if industry_candidates and industry_built < get_ai_industry_quota(state, player, len(owned)):
        costs.append(FACTORY_COST)
    if development_owned:
        territory_ids = [terr.id for terr in development_owned]
        fortresses = sum(1 for terr in development_owned if terr.id in state.fortress_territory_ids)
        if 0 < fortresses < get_ai_player_fortress_quota(state, player, len(development_owned)) and any(
            terr.id not in state.fortress_territory_ids and get_ai_territory_threat(state, terr, player) > 0
            for terr in development_owned
        ):
            costs.append(FORTRESS_COST)
        knowledge_quota = get_ai_player_knowledge_quota(state, player, len(development_owned))
        if count_component_universities(state, territory_ids) < knowledge_quota and any(
            can_add_university(state, terr.id) for terr in development_owned
        ):
            costs.append(UNIVERSITY_COST)
        if count_component_cultural_centers(state, territory_ids) < knowledge_quota and any(
            can_add_cultural_center(state, terr.id) for terr in development_owned
        ):
            costs.append(CULTURAL_CENTER_COST)
    return min(costs) if costs else 0


def get_ai_construction_savings(
    state: GameState, player: int, development_owned: List[Territory], owned: List[Territory],
) -> int:
    """Ce qu'une IA garde en caisse pour son prochain amenagement.

    Sans cette epargne, les mercenaires raflaient chaque tour tout le revenu
    et l'IA ne batissait que les tours ou un seul revenu couvrait le prix et
    la reserve. Elle met desormais de cote une part de son revenu (selon sa
    doctrine) jusqu'a reunir le prix du chantier et sa reserve ; le reste
    du revenu continue de payer des regiments.
    """
    cost = get_ai_pending_construction_cost(state, player, development_owned, owned)
    if cost <= 0:
        return 0
    available = max(0, state.player_money.get(player, 0) - get_ai_war_chest_target(state, player))
    target = cost + get_ai_development_reserve(state, player)
    share = get_ai_doctrine_setting(state, player, "construction_savings_percent")
    mercenary_floor = calculate_player_income(state, player) * (100 - share) // 100
    mercenary_budget = min(available, max(available - target, mercenary_floor))
    return available - mercenary_budget


def find_regular_ai_mercenary_purchase(
    state: GameState, player: int, owned: List[Territory], rng=random, savings: int = 0,
):
    """Convertit en mercenaires tout ce qui depasse le magot d'operations.

    Les mercenaires sont le puits sans fond des achats IA : c'est donc ici
    que l'epargne dirigee se joue. Ce que ``get_ai_war_chest_target`` met
    de cote reste en caisse pour un missile, ``savings`` pour le prochain
    amenagement ; le reste part en regiments.
    """
    disponible = state.player_money[player] - get_ai_war_chest_target(state, player) - max(0, savings)
    quantity = disponible // MERCENARY_COST
    if quantity <= 0:
        return None

    def recruit(quantity=quantity, owned=list(owned)):
        add_regular_ai_mercenaries(state, owned, quantity, rng)

    # La levee clot les achats du tour : relancee, elle reprendrait sa part
    # du revenu sur l'epargne du chantier.
    recruit.ends_purchases = True
    return quantity * MERCENARY_COST, recruit


def find_ai_wonder_purchase(
    state: GameState, player: int, rng=random,
    cell_width: Optional[float] = None, cell_height: Optional[float] = None,
):
    if not is_ai_player(state, player) or has_built_wonder_this_turn(state, player):
        return None
    available_wonders = get_buildable_wonder_types(state, player)
    if not available_wonders:
        return None
    candidates = [
        territory for territory in state.territories
        if territory.owner == player
        and not is_sanctuary_territory(state, territory.id)
        and get_wonder_type_at_territory(state, territory.id) is None
    ]
    if not candidates:
        return None
    wonder_type = available_wonders[0]
    target = max(
        candidates,
        key=lambda territory: (
            calculate_territory_income(state, territory),
            len(territory.neighbors),
            territory.regiments,
            -territory.id,
        ),
    )
    if wonder_type == "daedalus_forge" and cell_width and cell_height:
        # La Forge de Dedale ne rend gratuits que les ponts dont une extremite
        # est son propre territoire : l'IA la pose donc la ou le plus de ponts
        # restent a batir, et non sur sa province la plus riche.
        target = max(
            candidates,
            key=lambda territory: (
                count_buildable_bridges_from_territory(state, territory.id, cell_width, cell_height),
                calculate_territory_income(state, territory),
                len(territory.neighbors),
                territory.regiments,
                -territory.id,
            ),
        )
    if is_apocalypse_wonder_type(wonder_type):
        # Le sceau se batit en cinq versements sur un meme territoire :
        # l'IA reprend son propre chantier s'il en existe un, et n'en ouvre
        # un nouveau que si elle n'en a aucun.
        en_cours = [
            territory for territory in candidates
            if get_apocalypse_site_stages(state, territory.id) > 0
            and state.apocalypse_site_owners.get(territory.id) == player
        ]
        if en_cours:
            target = max(en_cours, key=lambda territory: (
                get_apocalypse_site_stages(state, territory.id), -territory.id,
            ))
        return (
            get_wonder_cost(state, player, wonder_type),
            lambda terr=target, joueur=player: advance_apocalypse_site(state, terr.id, joueur),
        )
    return (
        get_wonder_cost(state, player, wonder_type),
        lambda terr=target, kind=wonder_type: build_wonder(state, terr.id, kind),
    )


AI_FORGE_BRIDGES_PER_TURN = 2


def choose_ai_forge_bridge_targets(
    state: GameState, player: int, cell_width: float, cell_height: float,
) -> List[int]:
    """Les rives que l'IA maitresse de la Forge de Dedale veut relier.

    Les ponts partant du territoire de la Forge sont gratuits pour son
    controleur. L'IA en jette deux sortes, et seulement celles-la :
    - vers un de ses territoires qu'elle ne peut pas rejoindre par la terre
      (ses troupes circulent alors entre les deux) ;
    - vers un territoire attaquable plus faible que la garnison de la Forge
      (une proie, que la Forge ne doit pas craindre en retour).
    Jamais vers un adversaire plus fort : le pont exposerait la merveille.
    Le classement : les territoires cles d'abord, puis la jonction de ses
    terres, puis la proie la plus faible.
    """
    forge_id = state.wonder_territories.get("daedalus_forge")
    if forge_id is None or not (0 <= forge_id < len(state.territories)):
        return []
    forge = state.territories[forge_id]
    if forge.owner != player or get_wonder_controller(state, "daedalus_forge") != player:
        return []
    if cell_width is None or cell_height is None or cell_width <= 0 or cell_height <= 0:
        return []
    ranked = []
    for other in state.territories:
        if other.id == forge_id or other.id in forge.neighbors:
            continue
        if tuple(sorted((forge_id, other.id))) in state.bridge_links:
            continue
        if other.owner == player:
            if can_move_between(state, forge, other):
                continue
            kind = 1
        else:
            if other.owner < 0 or is_onu_player(state, other.owner):
                continue
            if is_sanctuary_territory(state, other.id) or is_submitted_territory(state, other.id):
                continue
            if is_attack_blocked_by_alliance(state, player, other.owner):
                continue
            if is_territory_protected_from_ai_attacks(state, other.id):
                continue
            if other.regiments >= forge.regiments - 1:
                continue
            kind = 0
        if find_bridge_connection_points(state, forge_id, other.id, cell_width, cell_height) is None:
            continue
        ranked.append((
            get_ai_territory_importance(state, other.id, other.owner) if other.owner == player
            else (1 if get_ai_territory_importance(state, other.id, other.owner) > 0 else 0),
            kind,
            -other.regiments,
            -other.id,
            other.id,
        ))
    ranked.sort(reverse=True)
    return [item[-1] for item in ranked]


def build_ai_forge_bridges(
    state: GameState, player: int, cell_width: float, cell_height: float,
) -> List[str]:
    """Jette les ponts gratuits de la Forge de Dedale pour une IA (au plus
    ``AI_FORGE_BRIDGES_PER_TURN`` par tour)."""
    messages: List[str] = []
    for _ in range(AI_FORGE_BRIDGES_PER_TURN):
        targets = choose_ai_forge_bridge_targets(state, player, cell_width, cell_height)
        if not targets:
            break
        forge_id = state.wonder_territories["daedalus_forge"]
        key = tuple(sorted((forge_id, targets[0])))
        points = find_bridge_connection_points(state, key[0], key[1], cell_width, cell_height)
        if points is None:
            break
        add_bridge(state, key, points)
        message = (
            f"Tour {state.turn}: J{player + 1} construit un pont entre "
            f"{state.territories[key[0]].name} et {state.territories[key[1]].name} "
            f"gratuitement (Forge de Dedale)."
        )
        record_major_event(state, message)
        record_replay_snapshot(state, message, force=True)
        messages.append(message)
    return messages


def count_component_universities(state: GameState, territory_ids: List[int]) -> int:
    return len(state.university_territory_ids & set(territory_ids))


def count_component_cultural_centers(state: GameState, territory_ids: List[int]) -> int:
    return sum(get_cultural_center_count(state, tid) for tid in territory_ids)


def get_ai_knowledge_quota(
    territory_count: int,
    territories_per_building: int = AI_TERRITORIES_PER_KNOWLEDGE_BUILDING,
) -> int:
    """Combien d'universites (et de centres culturels) vise une IA de cette taille.

    La tranche vient de sa doctrine : le batisseur et l'artificier batissent
    tous les trois territoires, le conquerant tous les huit.
    """
    return max(1, territory_count // max(1, territories_per_building))


def get_ai_player_knowledge_quota(state: GameState, player: int, territory_count: int) -> int:
    return get_ai_knowledge_quota(
        territory_count,
        get_ai_doctrine_setting(state, player, "territories_per_knowledge_building"),
    )


def find_regular_ai_knowledge_expansion(
    state: GameState, player: int, owned: List[Territory], rng=random,
):
    """Universite ou centre culturel supplementaire, paye sur le superflu.

    Passe le premier equipement du bloc national, l'IA continue a batir
    tant qu'elle reste sous son quota (cf. ``get_ai_knowledge_quota``) : la
    science grimpe assez pour lui ouvrir les missiles et le quatrieme de,
    la culture assez pour declencher ses annexations. Elle alterne entre
    les deux, le retard d'abord, et n'engage la depense que si la caisse
    couvre aussi ``AI_DEVELOPMENT_SURPLUS_RESERVE`` : le reste part en
    mercenaires, un empire savant mais sans garnison ne tiendrait pas.
    """
    if not owned:
        return None
    territory_ids = [terr.id for terr in owned]
    quota = get_ai_player_knowledge_quota(state, player, len(owned))
    reserve = get_ai_development_reserve(state, player)
    money = state.player_money.get(player, 0)

    university_count = count_component_universities(state, territory_ids)
    cultural_count = count_component_cultural_centers(state, territory_ids)

    def university_action():
        if university_count >= quota or money < UNIVERSITY_COST + reserve:
            return None
        candidates = [terr for terr in owned if can_add_university(state, terr.id)]
        if not candidates:
            return None
        target = choose_regular_ai_university_target(state, candidates, player, rng)
        return UNIVERSITY_COST, lambda terr=target: add_university(state, terr.id)

    def cultural_action():
        if cultural_count >= quota or money < CULTURAL_CENTER_COST + reserve:
            return None
        candidates = [terr for terr in owned if can_add_cultural_center(state, terr.id)]
        if not candidates:
            return None
        target = choose_regular_ai_development_target(state, candidates, player, rng)
        return CULTURAL_CENTER_COST, lambda terr=target: add_cultural_center(state, terr.id, age=0)

    # A egalite la science passe devant : c'est elle qui debloque les armes.
    order = (
        (university_action, cultural_action) if university_count <= cultural_count
        else (cultural_action, university_action)
    )
    for build in order:
        action = build()
        if action is not None:
            return action
    return None


def find_regular_ai_surplus_development(
    state: GameState, player: int, owned: List[Territory], rng=random,
    all_owned: Optional[List[Territory]] = None,
):
    """Ce qu'une IA fait de son superflu une fois son bloc national equipe.

    Trois chantiers se disputent l'argent qui reste : fortifier une
    frontiere de plus, pousser la science et la culture, ou equiper
    d'industrie un territoire de plus (sur ``all_owned``, tout ce que l'IA
    controle). Celui qui est le plus en retard sur son quota passe devant,
    si bien qu'aucun n'etouffe les autres. Ce qu'ils laissent part en
    mercenaires, moins l'epargne de ``get_ai_construction_savings``.
    """
    if not owned:
        return None
    all_owned = all_owned if all_owned is not None else owned
    territory_ids = [terr.id for terr in owned]
    fortress_quota = get_ai_player_fortress_quota(state, player, len(owned))
    knowledge_quota = 2 * get_ai_player_knowledge_quota(state, player, len(owned))
    industry_quota = get_ai_industry_quota(state, player, len(all_owned))
    fortresses = sum(1 for terr in owned if terr.id in state.fortress_territory_ids)
    knowledge = (
        count_component_universities(state, territory_ids)
        + count_component_cultural_centers(state, territory_ids)
    )
    industry = sum(1 for terr in all_owned if get_industrial_structure_count(state, terr.id) > 0)
    projects = [
        (fortresses, fortress_quota, 0, lambda: find_regular_ai_extra_fortress_purchase(state, player, owned, rng)),
        (knowledge, knowledge_quota, 1, lambda: find_regular_ai_knowledge_expansion(state, player, owned, rng)),
    ]
    if industry_quota > 0:
        projects.append(
            (industry, industry_quota, 2, lambda: find_regular_ai_industrial_expansion(state, player, all_owned, rng)),
        )
    # Le plus en retard d'abord : avancement = bati / quota, compare sans
    # division ; a egalite, l'ordre historique (murs, savoir, industrie).
    def compare(a, b):
        left, right = a[0] * b[1], b[0] * a[1]
        if left != right:
            return -1 if left < right else 1
        return a[2] - b[2]

    for _, _, _, build in sorted(projects, key=cmp_to_key(compare)):
        action = build()
        if action is not None:
            return action
    return None


def find_next_regular_ai_purchase(state: GameState, player: int, rng=random):
    owned = [terr for terr in state.territories if terr.owner == player]
    if not owned:
        return None
    owned.sort(key=lambda terr: terr.id)

    # Les achats IA visent d'abord le bloc contigu qui peut devenir nation.
    nation_component = find_player_nation_development_component(state, player, rng)
    development_ids = set(nation_component) if nation_component is not None else {terr.id for terr in owned}
    development_owned = [terr for terr in owned if terr.id in development_ids]
    if not development_owned:
        development_owned = owned

    fortress_action = find_regular_ai_fortress_purchase(state, player, development_owned, rng)
    if fortress_action is not None:
        return fortress_action

    industrial_types = get_component_industrial_types(state, [terr.id for terr in development_owned])
    if not industrial_types:
        return find_regular_ai_industrial_purchase(state, player, development_owned, None, rng)

    development_tid_list = [terr.id for terr in development_owned]
    if not component_has_temple(state, development_tid_list):
        temple_candidates = [terr for terr in development_owned if can_add_temple(state, terr.id)]
        if temple_candidates:
            target = choose_regular_ai_development_target(state, temple_candidates, player, rng)
            return TEMPLE_COST, lambda terr=target: add_temple(state, terr.id)

    if not component_has_cultural_center(state, development_tid_list):
        cultural_candidates = [terr for terr in development_owned if can_add_cultural_center(state, terr.id)]
        if cultural_candidates:
            target = choose_regular_ai_development_target(state, cultural_candidates, player, rng)
            return CULTURAL_CENTER_COST, lambda terr=target: add_cultural_center(state, terr.id, age=0)

    if not component_has_university(state, development_tid_list):
        university_candidates = [terr for terr in development_owned if can_add_university(state, terr.id)]
        if university_candidates:
            target = choose_regular_ai_university_target(state, university_candidates, player, rng)
            return UNIVERSITY_COST, lambda terr=target: add_university(state, terr.id)

    if len(industrial_types) < 2:
        action = find_regular_ai_industrial_purchase(
            state, player, development_owned,
            get_missing_component_industrial_types(state, development_tid_list, rng), rng,
        )
        if action is not None:
            return action
        return find_regular_ai_mercenary_purchase(state, player, owned, rng)

    if len(industrial_types) < 3:
        action = find_regular_ai_industrial_purchase(
            state, player, development_owned,
            get_missing_component_industrial_types(state, development_tid_list, rng), rng,
        )
        if action is not None:
            return action
        return find_regular_ai_mercenary_purchase(state, player, owned, rng)

    surplus_action = find_regular_ai_surplus_development(state, player, development_owned, rng, owned)
    if surplus_action is not None:
        return surplus_action

    savings = get_ai_construction_savings(state, player, development_owned, owned)
    return find_regular_ai_mercenary_purchase(state, player, owned, rng, savings)


def find_next_commercial_city_purchase(state: GameState, player: int, rng=random):
    if not is_commercial_city_player(state, player):
        return None
    owned = [terr for terr in state.territories if terr.owner == player]
    if not owned:
        return None
    owned.sort(key=lambda terr: terr.id)
    capital_id = get_commercial_city_capital_id(state, player)
    if capital_id is None:
        return None
    capital = state.territories[capital_id]

    # Ordre d'achat CC : capitale d'abord, puis diversification industrielle
    # sur les territoires acquis avant de continuer l'expansion.
    if capital.id not in state.fortress_territory_ids:
        return FORTRESS_COST, lambda terr=capital: add_commercial_city_fortress(state, terr.id)

    if get_industrial_structure_count(state, capital.id) == 0:
        structure_type = rng.choice(["factory", "airport", "port"])
        cost = {"factory": FACTORY_COST, "airport": AIRPORT_COST, "port": PORT_COST}[structure_type]
        return cost, lambda terr=capital, structure_type=structure_type: add_industrial_structure(state, terr.id, structure_type)

    if not has_temple(state, capital.id):
        return TEMPLE_COST, lambda terr=capital: add_temple(state, terr.id)

    if get_cultural_center_count(state, capital.id) < 1 and can_add_cultural_center(state, capital.id):
        return CULTURAL_CENTER_COST, lambda terr=capital: add_cultural_center(state, terr.id, age=0)

    if can_add_university(state, capital.id):
        return UNIVERSITY_COST, lambda terr=capital: add_university(state, terr.id)

    missing_industries = get_missing_player_industrial_types(state, player, rng)
    if missing_industries:
        industrial_candidates = [terr for terr in owned if get_industrial_structure_count(state, terr.id) == 0]
        if industrial_candidates:
            structure_type = rng.choice(missing_industries)
            cost = {"factory": FACTORY_COST, "airport": AIRPORT_COST, "port": PORT_COST}[structure_type]
            target = choose_regular_ai_development_target(state, industrial_candidates, player, rng)
            return cost, lambda terr=target, structure_type=structure_type: add_industrial_structure(state, terr.id, structure_type)

    candidates = [
        terr for terr in state.territories
        if terr.owner != player
        and terr.id not in state.golden_territory_ids
        and not is_commercial_city_capital(state, terr.id)
        and not is_any_capital_territory(state, terr.id)
        and can_commercial_city_gain_territory(state, player, terr.id)
    ]
    if not candidates:
        return None
    terr = rng.choice(candidates)
    cost = max(1, calculate_corruption_cost(state, terr, attacker=player)[0])
    return cost, lambda terr=terr: transfer_territory_to_commercial_city(state, terr.id, player)


def execute_commercial_city_economic_actions(state: GameState, player: int, rng=random) -> int:
    ensure_player_economy(state, player)
    actions = 0
    if ai_needs_new_capital_as_nation(state, player):
        target = choose_ai_new_capital_target(state, player, rng)
        if target is not None and state.player_money[player] >= CHANGE_CAPITAL_COST:
            state.player_money[player] -= CHANGE_CAPITAL_COST
            change_ai_capital_without_ui(state, player, target.id)
            message = f"Tour {state.turn}: J{player + 1}, nation sans capitale controlee, deplace sa capitale a {target.name}."
            record_major_event(state, message)
            actions += 1
        if actions > 0:
            refresh_nation_states(state, trigger_player=player)
            return actions
    while True:
        action = find_next_commercial_city_purchase(state, player, rng)
        if action is None:
            break
        cost, callback = action
        if state.player_money[player] < cost:
            break
        state.player_money[player] -= cost
        callback()
        actions += 1
    if actions > 0:
        refresh_nation_states(state, trigger_player=player)
    return actions


def execute_ai_economic_actions(
    state: GameState, player: int, rng=random,
    cell_width: Optional[float] = None, cell_height: Optional[float] = None,
) -> int:
    if not is_ai_player(state, player) or is_onu_player(state, player):
        return 0
    if is_colonized_player(state, player):
        return 0
    # Les ponts de la Forge de Dedale ne coutent rien : ils passent avant
    # tout achat, et l'epargne pour une merveille ne les retarde pas.
    forge_bridges = (
        len(build_ai_forge_bridges(state, player, cell_width, cell_height))
        if cell_width and cell_height else 0
    )
    return forge_bridges + _execute_ai_purchases(state, player, rng, cell_width, cell_height)


def _execute_ai_purchases(
    state: GameState, player: int, rng=random,
    cell_width: Optional[float] = None, cell_height: Optional[float] = None,
) -> int:
    if is_commercial_city_player(state, player):
        return execute_commercial_city_economic_actions(state, player, rng)
    ensure_player_economy(state, player)
    actions = 0

    # Priorite absolue des IA : construire les merveilles disponibles des que
    # le seuil (science ou culture selon la merveille) et le prix sont
    # atteints. Si l'argent manque, l'IA epargne au lieu de le disperser
    # dans des achats secondaires.
    while get_buildable_wonder_types(state, player):
        wonder_action = find_ai_wonder_purchase(state, player, rng, cell_width, cell_height)
        if wonder_action is None:
            break
        cost, callback = wonder_action
        if state.player_money[player] < cost:
            return actions
        state.player_money[player] -= cost
        callback()
        actions += 1

    if ai_needs_new_capital_as_nation(state, player):
        target = choose_ai_new_capital_target(state, player, rng)
        if target is not None and state.player_money[player] >= CHANGE_CAPITAL_COST:
            state.player_money[player] -= CHANGE_CAPITAL_COST
            change_ai_capital_without_ui(state, player, target.id)
            message = f"Tour {state.turn}: J{player + 1}, nation sans capitale controlee, deplace sa capitale a {target.name}."
            record_major_event(state, message)
            actions += 1
        if actions > 0:
            refresh_nation_states(state, trigger_player=player)
            return actions
    elif ai_should_move_capital_to_mainland(state, player):
        target = choose_ai_mainland_capital_target(state, player, rng)
        if target is not None and state.player_money[player] >= CHANGE_CAPITAL_COST:
            state.player_money[player] -= CHANGE_CAPITAL_COST
            change_ai_capital_without_ui(state, player, target.id)
            message = (
                f"Tour {state.turn}: J{player + 1}, capitale prisonniere d'une ile isolee, "
                f"la deplace sur le continent a {target.name}."
            )
            record_major_event(state, message)
            actions += 1
        if actions > 0:
            refresh_nation_states(state, trigger_player=player)
            return actions
    while True:
        action = find_next_regular_ai_purchase(state, player, rng)
        if action is None:
            break
        cost, callback = action
        if state.player_money[player] < cost:
            break
        state.player_money[player] -= cost
        callback()
        actions += 1
        if getattr(callback, "ends_purchases", False):
            break
    if actions > 0:
        refresh_nation_states(state, trigger_player=player)
    return actions


# ----------------------------------------------------------------------
# Territoires aux proprietes particulieres
# ----------------------------------------------------------------------
#
# Trois territoires tires au hasard a la mise en place, chacun avec une
# propriete qui le rend digne d'etre conquis. Le Trone des Ralliements et la
# Veine inepuisable recompensent la duree de possession : le compteur repart
# de zero a chaque changement de proprietaire. Les registres sont lus par
# ``getattr`` : x45 applique ces regles par duck typing a GraphicalGame, qui
# ne porte pas ces attributs.

RALLY_THRONE = "rally_throne"
ENDLESS_VEIN = "endless_vein"
INVIOLABLE_GROUND = "inviolable_ground"
SPECIAL_TERRITORY_KINDS = (RALLY_THRONE, ENDLESS_VEIN, INVIOLABLE_GROUND)
SPECIAL_TERRITORY_DEFINITIONS = {
    RALLY_THRONE: {
        "name": "Trone des Ralliements",
        "effect": (
            "Tous les 10 tours de possession, un territoire tire au hasard sur "
            "la carte se rallie a son proprietaire, avec sa garnison"
        ),
    },
    ENDLESS_VEIN: {
        "name": "Veine inepuisable",
        "effect": (
            "Rapporte 50 ecus par tour a son proprietaire, 100 au-dela de 10 tours "
            "de possession ; ne s'epuise jamais"
        ),
    },
    INVIOLABLE_GROUND: {
        "name": "Sol inviolable",
        "effect": "Les amenagements construits sur ce territoire ne peuvent jamais etre detruits",
    },
}
RALLY_THRONE_INTERVAL_TURNS = 10
# Un montant fixe, comme les mines et les ruines : ni multiplie par une
# capitale, ni divise par le statut de nation ou par l'age de tenebres.
ENDLESS_VEIN_INCOME = 50
ENDLESS_VEIN_SEASONED_INCOME = 100
ENDLESS_VEIN_SEASONING_TURNS = 10


def get_special_territories(state) -> Dict[str, int]:
    return getattr(state, "special_territories", None) or {}


def get_special_territory_id(state, kind: str) -> Optional[int]:
    territory_id = get_special_territories(state).get(kind)
    if territory_id is None or not (0 <= territory_id < len(state.territories)):
        return None
    return territory_id


def sanitize_special_territories(state) -> None:
    """Oublie les sortes inconnues et les territoires hors de la carte."""
    territories = getattr(state, "special_territories", None)
    if territories is None:
        return
    state.special_territories = {
        kind: int(tid) for kind, tid in territories.items()
        if kind in SPECIAL_TERRITORY_KINDS and 0 <= int(tid) < len(state.territories)
    }
    state.special_territory_holders = {
        kind: record for kind, record in state.special_territory_holders.items()
        if kind in state.special_territories
    }


def get_special_territory_kinds(state, territory_id: int) -> List[str]:
    return [
        kind for kind in SPECIAL_TERRITORY_KINDS
        if get_special_territory_id(state, kind) == territory_id
    ]


def is_special_territory(state, territory_id: int) -> bool:
    return territory_id in get_special_territories(state).values()


def is_inviolable_ground(state, territory_id: int) -> bool:
    return get_special_territory_id(state, INVIOLABLE_GROUND) == territory_id


def sync_special_territory_holders(state) -> None:
    """Note qui tient chaque territoire particulier, et depuis quel tour.

    Appelee a chaque fin de tour de joueur : un territoire pris pendant le
    tour T est tenu depuis T, et repris par son ancien maitre au tour d'un
    autre joueur, son compteur repart quand meme de zero.
    """
    holders = getattr(state, "special_territory_holders", None)
    if holders is None:
        return
    for kind in SPECIAL_TERRITORY_KINDS:
        territory_id = get_special_territory_id(state, kind)
        if territory_id is None:
            holders.pop(kind, None)
            continue
        owner = state.territories[territory_id].owner
        record = holders.get(kind)
        if record is None or record[0] != owner:
            holders[kind] = [owner, state.turn]


def get_special_territory_holding_turns(state, kind: str) -> int:
    """Nombre de tours depuis lesquels le proprietaire actuel le tient."""
    territory_id = get_special_territory_id(state, kind)
    if territory_id is None:
        return 0
    record = (getattr(state, "special_territory_holders", None) or {}).get(kind)
    if record is None or record[0] != state.territories[territory_id].owner:
        return 0
    return max(0, state.turn - record[1])


def get_endless_vein_income(state, player: int) -> int:
    territory_id = get_special_territory_id(state, ENDLESS_VEIN)
    if territory_id is None or state.territories[territory_id].owner != player:
        return 0
    if get_special_territory_holding_turns(state, ENDLESS_VEIN) > ENDLESS_VEIN_SEASONING_TURNS:
        return ENDLESS_VEIN_SEASONED_INCOME
    return ENDLESS_VEIN_INCOME


def get_rally_throne_target_ids(state, player: int) -> List[int]:
    """Les territoires que le Trone peut rallier : tous ceux des autres,
    sauf les capitales, les territoires dores, ceux de l'ONU et ceux d'un
    joueur en paradis fiscal (regle dictee : il ne perd rien hors de la
    guerre, le Trone ne rallie pas chez lui)."""
    return [
        terr.id for terr in state.territories
        if terr.owner != player
        and not is_onu_player(state, terr.owner)
        and not is_tax_haven_protected_player(state, terr.owner)
        and not is_sanctuary_territory(state, terr.id)
        and not is_any_capital_territory(state, terr.id)
        and terr.id not in state.golden_territory_ids
    ]


def maybe_trigger_rally_throne(state, rng=random) -> Optional[str]:
    """Au debut d'un tour global : tous les dix tours de possession, un
    territoire tire au hasard se rallie au maitre du Trone, garnison comprise.

    Rien n'est tire hors echeance : le hasard d'une partie ou personne
    n'atteint l'echeance ne bouge pas d'un cran.
    """
    throne_id = get_special_territory_id(state, RALLY_THRONE)
    if throne_id is None:
        return None
    player = state.territories[throne_id].owner
    if player < 0 or is_onu_player(state, player):
        return None
    holding = get_special_territory_holding_turns(state, RALLY_THRONE)
    if holding <= 0 or holding % RALLY_THRONE_INTERVAL_TURNS != 0:
        return None
    candidates = get_rally_throne_target_ids(state, player)
    if not candidates:
        return None
    territory_id = rng.choice(sorted(candidates))
    territory = state.territories[territory_id]
    previous_owner = territory.owner
    territory.owner = player
    # Un ralliement, pas une capture : la garnison et les constructions
    # restent, les statuts de territoire soumis tombent.
    state.submitted_territory_ids.discard(territory_id)
    state.submitted_territory_overlords.pop(territory_id, None)
    state.submitted_territory_created_turns.pop(territory_id, None)
    for territory_ids in state.integrated_submitted_territories.values():
        territory_ids.discard(territory_id)
    refresh_last_stand_bonus_state(state)
    enforce_last_stand_bonus_limits(state)
    refresh_destroyed_commercial_cities(state)
    refresh_eliminated_human_players(state)
    refresh_nation_states(state, trigger_player=player)
    throne_name = SPECIAL_TERRITORY_DEFINITIONS[RALLY_THRONE]["name"]
    previous_label = f"J{previous_owner + 1}" if previous_owner >= 0 else "aucun joueur"
    message = (
        f"Tour {state.turn}: {throne_name} ({state.territories[throne_id].name}) : "
        f"{territory.name} quitte {previous_label} et se rallie a J{player + 1}, "
        f"avec ses {territory.regiments} regiment(s)."
    )
    record_major_event(state, message)
    record_replay_snapshot(state, message, force=True)
    return message

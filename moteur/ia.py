"""Decisions de combat et de deplacement des IA (etape 1c.3).

Miroirs fideles des fonctions de x45 : choix d'une attaque
(``find_ai_attack`` + ``ai_attack_score``), choix d'une concentration de fin
de tour (``compute_ai_move_target`` + ``compute_ai_move_sources`` +
``execute_ai_move_phase``). Aucun affichage : les fonctions retournent des
structures que l'appelant met en scene (x45) ou rediffuse (serveur).

Le pilote de tour IA complet (``play_ai_turn``) vit dans ``moteur/actions.py``.
"""

from __future__ import annotations

import random
from collections import deque
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from . import achats
from . import regles
from .etat import GameState, Territory

COMMERCIAL_CITY_TERRITORY_LIMIT = 10


def get_ai_behavior(state: GameState, player: int, rng=random) -> str:
    """Le comportement de combat d'une IA pour ce tour.

    Son profil le dicte d'ordinaire, mais deux situations passent avant.
    Une Cite commercante est toujours agressive. Et surtout, quand un rival
    attaquable touche a la victoire — la meme alerte que celle affichee aux
    joueurs — l'IA passe en ``very_aggressive`` : rien ne sert d'etre
    prudent face a quelqu'un qui gagne au tour suivant. L'etat d'urgence
    l'emporte meme sur la retraite d'un paradis fiscal acculé.
    """
    if regles.is_commercial_city_player(state, player):
        return "aggressive"
    if regles.is_ai_player(state, player) and regles.is_ai_facing_victory_alert(state, player):
        return "very_aggressive"
    if regles.is_ai_player(state, player) and player in state.last_stand_bonus_players:
        return "defensive"
    profile = regles.get_ai_personality(state, player, rng)
    if profile == "variable":
        return state.ai_current_behavior.get(player, "standard")
    return profile


def get_offensive_alliance_target_for_ai(state: GameState, ai_player: int) -> Optional[int]:
    regles.cleanup_expired_alliances(state)
    candidates: List[Tuple[int, int]] = []
    for (_human, ai), (target, expires_turn) in state.active_offensive_alliances.items():
        if ai == ai_player and state.turn < expires_turn and any(terr.owner == target for terr in state.territories):
            candidates.append((expires_turn, target))
    if not candidates:
        return None
    return max(candidates)[1]


def is_ai_attack_blocked_by_culture(state: GameState, attacker: int, defender: int) -> bool:
    # Ancienne immunite culturelle IA desactivee, comme dans x45.
    return False


def ai_attack_score(
    state: GameState, src: Territory, dst: Territory, behavior: str, rng=random,
    priority_target: Optional[int] = None,
) -> Optional[Tuple[Tuple[int, ...], bool]]:
    """Note une attaque possible ; ``None`` si le profil la refuse.

    ``priority_target`` est le joueur que le score de menace designe comme
    le plus dangereux (cf. ``regles.get_ai_priority_target``). Il ne rend
    aucune attaque legale ou illegale — les garde-fous de chaque profil
    valent toujours — mais il passe devant tous les autres criteres : a
    attaques egalement permises, l'IA frappe le meneur.
    """
    diff = src.regiments - dst.regiments
    priority = 1 if priority_target is not None and dst.owner == priority_target else 0
    # Les territoires aux proprietes particulieres passent juste apres le
    # meneur : a attaques egalement permises par le profil, l'IA les vise.
    special = 1 if regles.is_special_territory(state, dst.id) else 0
    if behavior == "very_aggressive":
        if src.regiments < 2:
            return None
        total_attack = diff >= 2 or src.regiments >= 6
        score = (
            priority,
            special,
            1 if total_attack else 0,
            src.regiments + max(0, -diff),
            diff,
            -dst.regiments,
            -dst.id,
        )
    elif behavior == "aggressive":
        if src.regiments < 3:
            return None
        total_attack = diff >= 6 or (src.regiments >= 8 and rng.random() < 0.18)
        score = (
            priority,
            special,
            1 if total_attack else 0,
            src.regiments,
            diff,
            -dst.regiments,
            -dst.id,
        )
    elif behavior == "defensive":
        if src.regiments < 5 or diff < 3:
            return None
        total_attack = diff > 14
        enemy_pressure = sum(
            state.territories[n].regiments
            for n in src.neighbors
            if state.territories[n].owner != state.current_player
            and not regles.is_attack_blocked_by_alliance(state, state.current_player, state.territories[n].owner)
        )
        score = (
            priority,
            special,
            1 if total_attack else 0,
            diff,
            -enemy_pressure,
            -dst.regiments,
            -dst.id,
        )
    else:
        if src.regiments < 4:
            return None
        total_attack = diff > 10
        score = (
            priority,
            special,
            1 if total_attack else 0,
            diff,
            src.regiments,
            -dst.regiments,
            -dst.id,
        )
    return score, total_attack


def find_ai_attack(state: GameState, rng=random) -> Optional[Tuple[Territory, Territory, bool]]:
    if regles.is_colonized_player(state, state.current_player):
        return None
    current_is_commercial = regles.is_commercial_city_player(state, state.current_player)
    palace_built = current_is_commercial and "golden_pact_palace" in state.wonder_territories
    if (
        current_is_commercial
        and not palace_built
        and regles.count_player_territories(state, state.current_player) >= COMMERCIAL_CITY_TERRITORY_LIMIT
    ):
        return None
    behavior = get_ai_behavior(state, state.current_player, rng)
    if palace_built:
        # Avec le Palais du Pacte d'Or, la CC agit comme une puissance
        # offensive contre tous sauf son unique allie — le controleur du
        # Palais. Sans controleur valide (territoire a l'ONU, fige ou aux
        # mains de la CC), elle attaque tout le monde ; la limite de
        # territoires est levee tant que le Palais existe.
        behavior = "very_aggressive"
    offensive_target = get_offensive_alliance_target_for_ai(state, state.current_player)
    if offensive_target is not None:
        behavior = "very_aggressive"
    # Le contrat d'alliance offensive prime : quand un humain a paye pour
    # designer une cible, l'IA ne va pas courir apres le meneur du moment.
    priority_target = (
        None if offensive_target is not None
        else regles.get_ai_priority_target(state, state.current_player)
    )
    candidates: List[Tuple[Tuple[int, ...], Territory, Territory, bool]] = []

    for src in state.territories:
        if src.owner != state.current_player:
            continue
        # Un territoire cle (capitale, +3/+5/mine de diamant, merveille) ne
        # se vide pas : une conquete n'y laisse qu'un regiment. Il n'attaque
        # que si, la cible prise, plus aucun voisin ne peut le frapper.
        key_source = regles.get_ai_territory_importance(state, src.id, state.current_player) > 0

        for neighbor_id in src.neighbors:
            dst = state.territories[neighbor_id]
            if dst.owner == state.current_player:
                continue
            if key_source and regles.get_ai_attack_force_threat(
                state, src, state.current_player, exclude_ids=(dst.id,),
            ) > 0:
                continue
            if offensive_target is not None and dst.owner != offensive_target:
                continue
            if regles.is_attack_blocked_by_alliance(state, state.current_player, dst.owner):
                continue
            if is_ai_attack_blocked_by_culture(state, state.current_player, dst.owner):
                continue
            if regles.is_territory_protected_from_ai_attacks(state, dst.id):
                continue
            if regles.is_submitted_territory(state, dst.id):
                continue
            if regles.is_sanctuary_territory(state, dst.id) and src.regiments < 40:
                # Les IA ignorent les sanctuaires ONU, sauf si le territoire
                # attaquant concentre au moins 40 regiments.
                continue
            scored = ai_attack_score(state, src, dst, behavior, rng, priority_target)
            if scored is None:
                continue
            score, total_attack = scored
            candidates.append((score, src, dst, total_attack))

    if not candidates:
        return None
    best_move = max(candidates, key=lambda item: item[0])
    return best_move[1], best_move[2], best_move[3]


def find_ai_expedition_target(
    state: GameState, src: Territory, cell_width: float, cell_height: float,
) -> Optional[Territory]:
    """La cible d'expedition maritime d'une IA : l'eligible le plus faible.

    Les traversees de plus de ``EXPEDITION_AI_MAX_DISTANCE_PX`` pixels sont
    ecartees : au-dela, les debarquements des IA echouaient trop souvent.
    Parmi les cibles restantes la distance ne departage pas, seul le nombre
    de regiments compte (le plus vulnerable d'abord, puis l'identifiant le
    plus bas). Les exclusions specifiques aux IA (territoires soumis,
    sanctuaires ONU sauf tres grosse armee) refletent ``find_ai_attack``.
    """
    best: Optional[Territory] = None
    for dst in state.territories:
        if dst.owner == state.current_player:
            continue
        if regles.is_submitted_territory(state, dst.id):
            continue
        if regles.is_sanctuary_territory(state, dst.id) and src.regiments < 40:
            continue
        if not regles.can_launch_expedition(state, src, dst, cell_width, cell_height):
            continue
        distance = regles.get_expedition_route_distance(
            state, src.id, dst.id, cell_width, cell_height,
        )
        if distance is None or distance > regles.EXPEDITION_AI_MAX_DISTANCE_PX:
            continue
        if best is None or (dst.regiments, dst.id) < (best.regiments, best.id):
            best = dst
    return best


def iter_ai_expedition_launches(
    state: GameState, cell_width: float, cell_height: float, rng=random,
):
    """Genere les departs d'expedition maritime du tour IA courant.

    Chaque territoire du joueur courant comptant au moins
    ``EXPEDITION_AI_MIN_REGIMENTS`` regiments, visite dans l'ordre des
    identifiants, tire une chance sur ``EXPEDITION_AI_LAUNCH_DENOMINATOR``
    de lancer une expedition vers la cible eligible la plus faible.
    L'appelant resout la traversee et le debarquement avant de demander le
    depart suivant : l'etat mute entre deux visites, l'eligibilite est donc
    evaluee au moment de chaque visite (miroir exact x45 <-> serveur).

    Une Cite commercante ne prend la mer qu'a partir du tour
    ``COMMERCIAL_CITY_EXPEDITION_FIRST_TURN``, et aucune IA ne tente une
    traversee de plus de ``EXPEDITION_AI_MAX_DISTANCE_PX`` pixels.
    """
    if regles.is_colonized_player(state, state.current_player):
        return
    if not regles.can_player_launch_expeditions(state, state.current_player):
        return
    current_is_commercial = regles.is_commercial_city_player(state, state.current_player)
    palace_built = current_is_commercial and "golden_pact_palace" in state.wonder_territories
    if (
        current_is_commercial
        and not palace_built
        and regles.count_player_territories(state, state.current_player) >= COMMERCIAL_CITY_TERRITORY_LIMIT
    ):
        return
    for territory_id in range(len(state.territories)):
        if state.phase != "playing":
            return
        src = state.territories[territory_id]
        if src.owner != state.current_player or src.regiments < regles.EXPEDITION_AI_MIN_REGIMENTS:
            continue
        if rng.randint(1, regles.EXPEDITION_AI_LAUNCH_DENOMINATOR) != 1:
            continue
        dst = find_ai_expedition_target(state, src, cell_width, cell_height)
        if dst is None:
            continue
        yield src, dst


def is_missile_target_in_range(
    state: GameState, terr: Territory, player: int, tier: int,
    cell_width: float, cell_height: float,
) -> bool:
    """La cible est-elle a portee du missile ouvert par ce palier ?

    Meme lecture que la boutique (``achats.tirer_missile``) : voisinage
    immediat au palier 1, ``regles.MISSILE_RANGE_PX`` au palier 2, toute la
    carte au palier 3.
    """
    if tier >= 3:
        return True
    if tier == 1:
        return regles.is_territory_adjacent_to_player(state, terr.id, player)
    distance = regles.get_distance_to_nearest_owned_territory(
        state, terr.id, player, cell_width, cell_height,
    )
    return distance is not None and distance <= regles.MISSILE_RANGE_PX


def find_ai_missile_target(
    state: GameState, cell_width: float, cell_height: float, rng=random,
) -> Optional[Territory]:
    """Le territoire que l'IA courante doit bombarder ce tour-ci, s'il existe.

    La doctrine est volontairement etroite. Le missile ne sert QUE contre
    les joueurs humains : entre elles, les IA se battent aux regiments.
    Il faut la science (une IA entre au palier 1 des
    ``regles.AI_SCIENCE_MISSILE_THRESHOLD`` points), l'argent garde de cote
    (cf. ``regles.get_ai_war_chest_target``), une partie deja installee, un
    missile recharge et le tirage au sort. Le rechargement, la frequence et
    la garnison minimale visee viennent de la doctrine : les quatre tirent,
    mais avec une parcimonie graduee — l'artificier des que la rampe est
    libre, l'equilibre un tour sur deux, le batisseur a contrecoeur, le
    conquerant presque jamais. Sans cette graduation une partie a huit IA
    scientifiques deviendrait un tir de barrage continu.

    Parmi les cibles a portee, celle ou le tir fait le plus mal : la plus
    grosse garnison d'abord, puis le territoire le plus riche.
    """
    player = state.current_player
    if not regles.is_ai_player(state, player) or regles.is_onu_player(state, player):
        return None
    if regles.is_colonized_player(state, player):
        return None
    if regles.is_simple_mode(state):
        return None
    if not regles.get_ai_doctrine_setting(state, player, "fires_missiles"):
        return None
    if state.turn < regles.AI_MISSILE_FIRST_TURN:
        return None
    tier = regles.get_player_missile_tier(state, player)
    if tier <= 0:
        return None
    if state.player_money.get(player, 0) < regles.MISSILE_COST:
        return None
    rechargement = regles.get_ai_doctrine_setting(state, player, "missile_cooldown_turns")
    derniere = state.ai_last_missile_turns.get(player)
    if derniere is not None and state.turn - derniere < rechargement:
        return None
    if rng.randint(1, regles.get_ai_doctrine_setting(state, player, "missile_denominator")) != 1:
        return None
    garnison_minimale = regles.get_ai_doctrine_setting(
        state, player, "missile_min_target_regiments",
    )

    candidates: List[Territory] = []
    for terr in state.territories:
        if terr.owner < 0 or terr.owner == player:
            continue
        if not regles.is_human_player_id(state, terr.owner):
            continue
        if regles.is_attack_blocked_by_alliance(state, player, terr.owner):
            continue
        if regles.is_territory_protected_from_ai_attacks(state, terr.id):
            continue
        if regles.is_submitted_territory(state, terr.id):
            continue
        if regles.is_sanctuary_territory(state, terr.id):
            continue
        if regles.is_missile_immune_territory(state, terr.id):
            continue
        if regles.player_controls_wonder(state, terr.owner, "selene_dome"):
            continue
        if terr.regiments < garnison_minimale:
            continue
        if not is_missile_target_in_range(state, terr, player, tier, cell_width, cell_height):
            continue
        candidates.append(terr)
    if not candidates:
        return None
    return max(candidates, key=lambda terr: (
        achats.calculate_missile_regiment_losses(terr.regiments, tier),
        regles.calculate_territory_income(state, terr),
        -terr.id,
    ))


def shortest_owned_path(state: GameState, start_id: int, target_id: int, owner: int) -> Optional[List[int]]:
    if start_id == target_id:
        return [start_id]
    queue = deque([start_id])
    previous: dict[int, Optional[int]] = {start_id: None}
    while queue:
        current = queue.popleft()
        for neighbor_id in state.territories[current].neighbors:
            neighbor = state.territories[neighbor_id]
            if neighbor.owner != owner or neighbor_id in previous:
                continue
            previous[neighbor_id] = current
            if neighbor_id == target_id:
                path = [target_id]
                cursor = current
                while cursor is not None:
                    path.append(cursor)
                    cursor = previous[cursor]
                path.reverse()
                return path
            queue.append(neighbor_id)
    return None


def compute_ai_move_target(state: GameState, rng=random) -> Optional[Tuple[Territory, Territory]]:
    behavior = get_ai_behavior(state, state.current_player, rng)
    frontline_enemies = [
        enemy for enemy in state.territories
        if enemy.owner != state.current_player
        and not regles.is_attack_blocked_by_alliance(state, state.current_player, enemy.owner)
        and any(state.territories[n].owner == state.current_player for n in enemy.neighbors)
    ]
    offensive_target = get_offensive_alliance_target_for_ai(state, state.current_player)
    if offensive_target is not None:
        targeted_frontline = [enemy for enemy in frontline_enemies if enemy.owner == offensive_target]
        if targeted_frontline:
            frontline_enemies = targeted_frontline
            behavior = "aggressive"
    else:
        # Meme raisonnement, mais choisi par l'IA elle-meme : si un joueur
        # se detache, la concentration de fin de tour se masse face a lui.
        priority_target = regles.get_ai_priority_target(state, state.current_player)
        if priority_target is not None:
            targeted_frontline = [
                enemy for enemy in frontline_enemies if enemy.owner == priority_target
            ]
            if targeted_frontline:
                frontline_enemies = targeted_frontline
                behavior = "aggressive"

    if not frontline_enemies:
        return None
    # Meme preference pour la concentration de fin de tour : s'il y a un
    # territoire aux proprietes particulieres sur le front, on se masse face a
    # lui (parmi les cibles deja retenues).
    special_frontline = [
        enemy for enemy in frontline_enemies if regles.is_special_territory(state, enemy.id)
    ]
    if special_frontline:
        frontline_enemies = special_frontline

    if behavior == "aggressive":
        target_enemy = max(frontline_enemies, key=lambda terr: (
            terr.owner == offensive_target, terr.regiments, len(terr.neighbors), -terr.id))
    elif behavior == "defensive":
        owned_borders = [
            terr for terr in state.territories
            if terr.owner == state.current_player
            and any(state.territories[n].owner != state.current_player for n in terr.neighbors)
        ]
        if not owned_borders:
            return None
        weakest_border = min(owned_borders, key=lambda terr: (terr.regiments, terr.id))
        enemy_neighbors = [
            state.territories[n]
            for n in weakest_border.neighbors
            if state.territories[n].owner != state.current_player
            and not regles.is_attack_blocked_by_alliance(state, state.current_player, state.territories[n].owner)
        ]
        if not enemy_neighbors:
            return None
        target_enemy = max(enemy_neighbors, key=lambda terr: (terr.regiments, -terr.id))
    else:
        target_enemy = max(frontline_enemies, key=lambda terr: (terr.regiments, -terr.id))

    border_candidates = [
        state.territories[nid]
        for nid in target_enemy.neighbors
        if state.territories[nid].owner == state.current_player
    ]
    if not border_candidates:
        return None

    best_border: Optional[Tuple[Tuple[int, int, int, int], Territory]] = None
    for border in border_candidates:
        reachable_sources = [
            src for src in state.territories
            if src.owner == state.current_player
            and get_ai_movable_regiments(state, src) > 0
            and src.id != border.id
            and regles.can_move_between(state, src, border)
        ]
        movable_total = sum(get_ai_movable_regiments(state, src) for src in reachable_sources)
        if behavior == "aggressive":
            score = (movable_total, target_enemy.regiments, -border.regiments, -border.id)
        elif behavior == "defensive":
            pressure = sum(
                state.territories[n].regiments
                for n in border.neighbors
                if state.territories[n].owner != state.current_player
                and not regles.is_attack_blocked_by_alliance(state, state.current_player, state.territories[n].owner)
            )
            score = (pressure, -border.regiments, movable_total, -border.id)
        else:
            score = (movable_total, -border.regiments, target_enemy.regiments, -border.id)
        if best_border is None or score > best_border[0]:
            best_border = (score, border)

    if best_border is None or best_border[0][0] <= 0:
        return None
    return target_enemy, best_border[1]


def get_ai_movable_regiments(state: GameState, src: Territory) -> int:
    """Ce qu'une IA peut retirer d'un territoire sans le degarnir : tout
    sauf un regiment, et sauf la garnison voulue sur un territoire cle."""
    return max(0, src.regiments - regles.get_ai_garrison_target(state, src, state.current_player))


def compute_ai_move_sources(state: GameState, border_id: int) -> List[Tuple[Territory, int]]:
    candidates: List[Tuple[Tuple[int, int, int], Territory, int]] = []
    for src in state.territories:
        if src.owner != state.current_player or src.regiments <= 1 or src.id == border_id:
            continue
        movable = get_ai_movable_regiments(state, src)
        if movable <= 0:
            continue
        path = shortest_owned_path(state, src.id, border_id, state.current_player)
        if path is None:
            continue
        distance = len(path) - 1
        score = (movable, -distance, -src.id)
        candidates.append((score, src, movable))

    candidates.sort(reverse=True, key=lambda item: item[0])
    return [(src, movable) for _, src, movable in candidates]


@dataclass
class AiMoveReport:
    """Concentration de fin de tour d'une IA (pour l'affichage/diffusion)."""

    moved: int
    border_id: int
    target_enemy_id: int
    used_sources: List[str] = field(default_factory=list)
    # Territoires cles regarnis avant la concentration offensive.
    defended: List[str] = field(default_factory=list)


def _move_regiments(state: GameState, border: Territory, budget: int) -> Tuple[int, List[str]]:
    """Achemine jusqu'a ``budget`` regiments vers ``border``, sources les
    mieux garnies d'abord, sans degarnir aucun territoire cle."""
    move_limit = regles.get_end_turn_move_limit(state)
    moved = 0
    used_sources: List[str] = []
    for src, movable in compute_ai_move_sources(state, border.id):
        if moved >= budget or state.turn_move_count >= move_limit:
            break
        moved_from_source = 0
        while (
            moved_from_source < movable and moved < budget
            and state.turn_move_count < move_limit and src.regiments > 1
        ):
            ok, _code = regles.move_one_regiment(state, src, border)
            if not ok:
                break
            moved_from_source += 1
            moved += 1
        if moved_from_source > 0:
            used_sources.append(f"{src.name} ({moved_from_source})")
    return moved, used_sources


def execute_ai_defensive_moves(state: GameState) -> List[Tuple[Territory, int, List[str]]]:
    """Regarnit les territoires cles menaces avant toute concentration.

    Dans l'ordre d'importance (capitale, puis +3/+5/mine de diamant, puis
    merveille), chaque territoire cle qui ne depasse pas ce que ses voisins
    peuvent lancer contre lui recoit des regiments pris ailleurs, jusqu'a
    combler l'ecart ou epuiser les deplacements du tour.
    """
    player = state.current_player
    exposed = []
    for terr in state.territories:
        if terr.owner != player:
            continue
        importance = regles.get_ai_territory_importance(state, terr.id, player)
        if importance <= 0:
            continue
        deficit = regles.get_ai_garrison_deficit(state, terr, player)
        if deficit > 0:
            exposed.append((-importance, -deficit, terr.id, terr))
    exposed.sort(key=lambda item: item[:3])
    reports = []
    for _, _, _, terr in exposed:
        if state.turn_move_count >= regles.get_end_turn_move_limit(state):
            break
        deficit = regles.get_ai_garrison_deficit(state, terr, player)
        if deficit <= 0:
            continue
        moved, used_sources = _move_regiments(state, terr, deficit)
        if moved > 0:
            reports.append((terr, moved, used_sources))
    return reports


def _strongest_hostile_neighbor(state: GameState, terr: Territory) -> Territory:
    hostile = [
        state.territories[n] for n in terr.neighbors
        if state.territories[n].owner != state.current_player
    ]
    if not hostile:
        return terr
    return max(hostile, key=lambda t: (t.regiments, -t.id))


def execute_ai_move_phase(state: GameState, rng=random) -> Optional[AiMoveReport]:
    move_limit = regles.get_end_turn_move_limit(state)
    if state.turn_move_count >= move_limit:
        return None
    defense = execute_ai_defensive_moves(state)
    defended = [f"{terr.name} (+{count})" for terr, count, _ in defense]
    defense_report = None
    if defense:
        first, _count, first_sources = defense[0]
        defense_report = AiMoveReport(
            sum(count for _, count, _ in defense), first.id,
            _strongest_hostile_neighbor(state, first).id,
            [source for _, _, sources in defense for source in sources],
            defended,
        )
    if state.turn_move_count >= move_limit:
        return defense_report
    move_target = compute_ai_move_target(state, rng)
    if move_target is None:
        return defense_report

    target_enemy, border = move_target
    sources = compute_ai_move_sources(state, border.id)
    if not sources:
        return defense_report

    moved = 0
    used_sources: List[str] = []
    remaining = move_limit - state.turn_move_count
    for src, movable in sources:
        if remaining <= 0:
            break
        to_move = min(remaining, movable)
        moved_from_source = 0
        while moved_from_source < to_move and state.turn_move_count < move_limit and src.regiments > 1:
            ok, _code = regles.move_one_regiment(state, src, border)
            if not ok:
                break
            moved_from_source += 1
            moved += 1
            remaining -= 1
        if moved_from_source > 0:
            used_sources.append(f"{src.name} ({moved_from_source})")

    if moved <= 0:
        return defense_report
    return AiMoveReport(moved, border.id, target_enemy.id, used_sources, defended)

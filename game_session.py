"""
Fait le pont entre le moteur `belote` (synchrone, pensé pour la console) et
des joueurs humains connectés en réseau (qui répondent de façon asynchrone,
au rythme d'un tap sur un téléphone).

Principe : chaque salon avec une partie en cours possède un thread dédié
(GameSession.run, lancé via socketio.start_background_task) qui rejoue very
exactement la logique de `belote.game.Donne.play()` / `Game.play_one_donne()`,
mais instrumentée pour diffuser l'état à chaque étape et pour bloquer (via un
threading.Event) quand c'est au tour d'un joueur humain, jusqu'à ce que sa
réponse arrive par Socket.IO depuis son téléphone.

On ne modifie aucun fichier du package `belote/` : on le réutilise tel quel.
"""

from __future__ import annotations

import logging
import random
import threading
import time
import uuid
from datetime import datetime, timezone

from belote.bidding import BiddingState
from belote.bots import DEFAULT_BOT_ID, create_bot, get_bot_info, get_bot_name, is_valid_bot
from belote.cards import Rank, cut_deck, deal, new_shuffled_deck
from belote.claim import find_claim, play_claim
from belote.dd import best_cards as solve_best_cards
from belote.game import DonneLog, Game
from belote.player import Player
from belote.scoring import (compute_donne_score, find_belotes, belote_points_by_team,
                            BELOTE_BONUS, DIX_DE_DER_CAPOT, DIX_DE_DER_NORMAL)
from belote.training_quiz import (CATEGORY_LABELS, QuizSnapshot, build_quiz,
                                  is_quiz_checkpoint)
from belote.trick import TrickState, team_of

from extensions import socketio
from declaration import maybe_offer as offer_declaration
from game_export import donne_to_export
from rooms import PLAYER_SEATS
from serialize import bid_action_to_dict, card_from_id, card_id, card_to_dict, sorted_hand

TRICK_COLLECT_PAUSE_RANGE = (1.6, 2.3)   # secondes pour "voir" le pli complet avant qu'il ne soit ramassé
LAST_TRICK_EXTRA_PAUSE = 1.0             # seconde supplémentaire pour lire les quatre dernières cartes
BOT_BID_THINK_RANGE = (0.9, 1.9)     # secondes de "réflexion" simulée d'un bot avant d'enchérir
BOT_CARD_THINK_RANGE = (0.8, 1.7)    # secondes de "réflexion" simulée d'un bot avant de jouer une carte
AUTO_CARD_PLAY_DELAY = 0.6          # pause avant de jouer la dernière carte

logger = logging.getLogger(__name__)
FINAL_BID_READ_PAUSE = 1.5         # laisser lire la dernière annonce avant de quitter les enchères
REDEAL_STAGE_PAUSE = 1.4            # ramassage puis redistribution après quatre passes


class GameContext:
    """Instantané mutable de l'état de jeu, relu à chaque diffusion (broadcast)."""

    def __init__(self):
        self.phase = "lobby"           # lobby | dealing | bidding | trick | donne_annulee | donne_end | game_end | error
        self.dealer = None
        self.donne_number = 0
        self.hands = {p: [] for p in PLAYER_SEATS}
        self.hand_suit_orders = {p: [] for p in PLAYER_SEATS}
        self.bidding_state: BiddingState | None = None
        self.current_trick: TrickState | None = None
        self.completed_trick_cards = None   # liste (seat, card) du dernier pli, affichée brièvement
        self.last_trick_winner_seat = None
        self.last_completed_trick = None        # persiste jusqu'au pli suivant (pour la pile cliquable)
        self.last_completed_trick_winner_seat = None
        self.tricks_won_this_donne = {0: 0, 1: 0}
        self.last_donne_result = None
        self.claim = None              # mains révélées uniquement lorsqu'un tablage est certain
        self.belote_team = None          # équipe détenant la belote (connue dès la fin des enchères)
        self.belote_holder_seat = None   # siège du détenteur Roi+Dame d'atout
        self.belotes = {}               # paires privées couleur -> siège (TA : jusqu'à quatre)
        self.belote_announcements = []  # annonces émises à la pose réelle du roi/de la dame
        self.waiting_seat = None
        self.waiting_kind = None       # "bid" | "card" | None
        self.pending_legal_bid = None
        self.pending_legal_cards = None
        self.turn_deadline = None      # échéance du coup courant (temps serveur), None si illimité
        self.error_message = None
        self.players_at_start = {}


class NetworkPlayer(Player):
    """Joueur web : attend un choix via Socket.IO, sauf pour les cartes automatiques.

    Voir GameSession.submit_bid/submit_card pour la réception des choix manuels.
    """

    def __init__(self, seat: int, session: "GameSession", name: str):
        super().__init__(seat, name)
        self.session = session

    def choose_bid(self, hand, bidding_state, legal_actions):
        return self.session._wait_for_choice(self.player_id, "bid")

    def choose_card(self, hand, trick_state, legal_cards):
        if len(hand) == 1 and hand[0] in legal_cards:
            self.session.sleep(AUTO_CARD_PLAY_DELAY)
            return hand[0]
        # Jeu automatique des singletons désactivé temporairement à la demande du joueur.
        # if trick_state.plays:
        #     suit_led = trick_state.plays[0][1].suit
        #     following = [card for card in hand if card.suit == suit_led]
        #     # Un seul choix légal ne suffit pas : la coupe et la défausse
        #     # restent manuelles, tout comme l'entame, s'il reste plusieurs cartes.
        #     if len(following) == 1 and following[0] in legal_cards:
        #         self.session.sleep(AUTO_CARD_PLAY_DELAY)
        #         return following[0]
        return self.session._wait_for_choice(self.player_id, "card")

    def notify(self, message: str) -> None:
        pass


class NetworkGame(Game):
    """Reprend Game/Donne du moteur, mais diffuse l'état à chaque étape atomique."""

    def __init__(self, players, target_score, session: "GameSession", rng=None, first_dealer=None):
        super().__init__(players, target_score=target_score, rng=rng, first_dealer=first_dealer)
        self.session = session

    def play_one_donne(self) -> DonneLog:
        if self.finished:
            raise ValueError("La partie est déjà terminée.")
        replay = self.session._take_replay_deal()
        if replay is not None:
            dealer, fixed_hands = replay
            self.dealer = dealer
            log = self._play_network_donne(dealer, fixed_hands=fixed_hands)
        else:
            log = self._play_network_donne(self.dealer)
        self.donne_logs.append(log)
        if not log.annulee:
            for team, pts in log.result.final_scores.items():
                self.cumulative_scores[team] += pts
            self._check_end_conditions(log.result)
        # Publish one complete snapshot; an export request never reads live hands.
        exported = donne_to_export(log, len(self.donne_logs), self.session.ctx.players_at_start,
                                   self.session.ctx.belote_announcements, self.session.ctx.claim)
        with self.session._lock:
            self.session._export_deals.append(exported)
            self.session._export_finished = self.finished
            self.session._export_winner = self.winner_team
        if log.result is not None:
            self.session.prepare_recap()
        self.session.broadcast()
        # Le donneur suivant est toujours le voisin de droite, même après une donne annulée.
        self.dealer = (self.dealer + 1) % 4
        return log

    def _play_network_donne(self, dealer: int, fixed_hands=None) -> DonneLog:
        ctx = self.session.ctx
        rng = self.rng
        redealing = ctx.phase == "donne_annulee"
        # Montée à table des spectateurs réservés entre deux donnes : le bot
        # est remplacé avant la distribution, donc le nouveau joueur reçoit
        # bien sa main. Aucune donne en cours n'est interrompue pour cela.
        self.session.apply_pending_takeovers()
        ctx.players_at_start = {
            str(seat): {"name": player.name, "team": team_of(seat),
                        "bot_id": self.session.bot_profiles.get(seat, {}).get("id")}
            for seat, player in self.players.items()
        }
        self.session.arm_fallback_bots()
        self.session.notify_players("notify_donne_start")

        if fixed_hands is not None:
            # Rejeu d'une manche en mode entraînement : mêmes cartes, même donneur.
            hands = {p: list(cards) for p, cards in fixed_hands.items()}
        else:
            deck = cut_deck(new_shuffled_deck(rng), rng)
            # Distribution en commençant par le voisin de droite du donneur,
            # dans le sens anti-horaire (index croissant, modulo).
            starting_player = (dealer + 1) % 4
            hands = deal(deck, starting_player)
        initial_hands = {p: list(h) for p, h in hands.items()}

        ctx.dealer = dealer
        # Numéro monotone, même lorsqu'une manche rejouée remplace la précédente
        # dans l'historique de la partie.
        ctx.donne_number = max(ctx.donne_number, len(self.donne_logs)) + 1
        ctx.hands = {p: list(h) for p, h in hands.items()}
        ctx.hand_suit_orders = {p: [] for p in PLAYER_SEATS}
        ctx.phase = "dealing" if redealing else "bidding"
        ctx.current_trick = None
        ctx.completed_trick_cards = None
        ctx.last_completed_trick = None
        ctx.last_completed_trick_winner_seat = None
        ctx.last_donne_result = None
        ctx.claim = None
        ctx.tricks_won_this_donne = {0: 0, 1: 0}

        bidding_state = BiddingState(dealer=dealer)
        ctx.bidding_state = bidding_state
        ctx.belote_team = None
        ctx.belote_holder_seat = None
        ctx.belotes = {}
        ctx.belote_announcements = []
        self.session.broadcast()
        if redealing:
            self.session.sleep(REDEAL_STAGE_PAUSE)
            ctx.phase = "bidding"
            self.session.broadcast()

        while not bidding_state.finished:
            p = bidding_state.current_player
            legal = bidding_state.legal_actions()
            ctx.waiting_seat = p
            ctx.waiting_kind = "bid"
            ctx.pending_legal_bid = legal
            self.session.begin_turn(p)
            self.session.broadcast()

            if not isinstance(self.players[p], NetworkPlayer):
                self.session.sleep(random.uniform(*BOT_BID_THINK_RANGE))

            action = self.players[p].choose_bid(hands[p], bidding_state, legal)
            bidding_state.apply(action)

            ctx.waiting_seat = None
            ctx.waiting_kind = None
            ctx.pending_legal_bid = None
            self.session.broadcast()
            if bidding_state.finished:
                # Diffuser puis laisser lire la dernière passe (ou surcoinche),
                # avant le premier pli comme avant un ramassage/une redistribution.
                self.session.sleep(FINAL_BID_READ_PAUSE)

        log = DonneLog(
            dealer=dealer,
            initial_hands=initial_hands,
            bidding_history=bidding_state.history,
            contract=bidding_state.contract,
            annulee=bidding_state.annulee,
        )

        if bidding_state.annulee:
            ctx.phase = "donne_annulee"
            self.session.broadcast()
            self.session.sleep(REDEAL_STAGE_PAUSE)
            return log

        contract = bidding_state.contract
        self.session.notify_players("notify_contract", contract)
        atout = contract.suit
        # Le premier pli est entamé par le voisin de droite du donneur.
        leader = (dealer + 1) % 4
        # Connue du moteur dès la fin des enchères pour calculer le score,
        # mais privée jusqu'à la première annonce réelle (ou au bilan final).
        ctx.belotes = find_belotes(initial_hands, atout)
        bonuses = belote_points_by_team(ctx.belotes)
        holders = list(ctx.belotes.values())
        belote_holder = holders[0] if len(holders) == 1 else None
        teams = [t for t in (0, 1) if bonuses[t]]
        belote_team = teams[0] if len(teams) == 1 else None
        ctx.belote_holder_seat = belote_holder
        ctx.belote_team = belote_team
        trick_points = {0: 0, 1: 0}
        tricks_won_by_team = {0: 0, 1: 0}
        last_trick_winner = leader

        ctx.phase = "trick"

        for _ in range(8):
            claim = find_claim(hands, leader, atout)
            if claim is not None:
                claimed = play_claim(hands, leader, atout, claim)
                log.claim = claim
                ctx.claim = {
                    "seat": claim.seat,
                    "reason": claim.reason,
                    "remaining_tricks": len(claimed),
                    "hands": {
                        str(seat): [card_to_dict(card) for card in
                                    self.session._sorted_display_hand(seat, hand, atout)]
                        for seat, hand in hands.items()
                    },
                }
                for trick in claimed:
                    trick_points[team_of(claim.seat)] += trick.points()
                    tricks_won_by_team[team_of(claim.seat)] += 1
                    log.tricks.append(list(trick.plays))
                    log.trick_winners.append(claim.seat)
                    self.session.notify_players("notify_trick_result", list(trick.plays), claim.seat)
                last_trick_winner = claim.seat
                ctx.tricks_won_this_donne = dict(tricks_won_by_team)
                ctx.current_trick = None
                ctx.completed_trick_cards = None
                ctx.last_trick_winner_seat = claim.seat
                ctx.last_completed_trick = list(claimed[-1].plays)
                ctx.last_completed_trick_winner_seat = claim.seat
                break
            trick = TrickState(leader=leader, atout=atout)
            ctx.current_trick = trick
            ctx.completed_trick_cards = None
            self.session.broadcast()

            last_trick = all(len(hand) == 1 for hand in hands.values())
            for _ in range(4):
                p = trick.current_player
                legal = trick.legal_cards_for(hands[p])
                if last_trick:
                    # Un seul choix par joueur : poser les quatre cartes ensemble,
                    # sans attente humaine/bot ni diffusion d'un pli partiel.
                    card = legal[0]
                else:
                    ctx.waiting_seat = p
                    ctx.waiting_kind = "card"
                    ctx.pending_legal_cards = legal
                    self.session.begin_turn(p)
                    self.session.broadcast()

                    if not isinstance(self.players[p], NetworkPlayer):
                        self.session.sleep(random.uniform(*BOT_CARD_THINK_RANGE))

                    card = self.players[p].choose_card(hands[p], trick, legal)
                if card not in legal:
                    raise ValueError(f"Le joueur {p} a tenté de jouer une carte illégale: {card}")
                trick.play(p, card)
                hands[p].remove(card)
                ctx.hands[p] = list(hands[p])
                if ctx.belotes.get(card.suit) == p and card.rank in (Rank.ROI, Rank.DAME):
                    ctx.belote_announcements.append({
                        "seat": p,
                        "suit": card.suit.name,
                        "label": "Rebelote !" if any(entry["suit"] == card.suit.name
                                                      for entry in ctx.belote_announcements) else "Belote !",
                        "card_id": card_id(card),
                    })
                    self.session.notify_players("notify_belote", p, card)

                ctx.waiting_seat = None
                ctx.waiting_kind = None
                ctx.pending_legal_cards = None
                if not last_trick:
                    self.session.broadcast()

            winner = trick.winner()
            last_trick_winner = winner
            trick_points[team_of(winner)] += trick.points()
            tricks_won_by_team[team_of(winner)] += 1
            ctx.tricks_won_this_donne = dict(tricks_won_by_team)

            log.tricks.append(list(trick.plays))
            log.trick_winners.append(winner)
            self.session.notify_players("notify_trick_result", list(trick.plays), winner)

            ctx.completed_trick_cards = list(trick.plays)
            ctx.last_trick_winner_seat = winner
            ctx.last_completed_trick = list(trick.plays)
            ctx.last_completed_trick_winner_seat = winner
            ctx.current_trick = None
            self.session.broadcast()
            self.session.sleep(random.uniform(*TRICK_COLLECT_PAUSE_RANGE) +
                               (LAST_TRICK_EXTRA_PAUSE if last_trick else 0))

            # Quiz d'entraînement : pause entre deux plis, après le ramassage
            # du pli et avant le suivant, à partir du 3e pli. Aucun temps de
            # joueur ne court ici.
            if (self.session.training_mode and not last_trick
                    and not self.session._stop
                    and self.session.is_training_quiz_checkpoint(len(log.tricks))):
                self.session.run_training_quiz_checkpoint(hands, log, contract)

            leader = winner

        capot_team = 0 if tricks_won_by_team[0] == 8 else (1 if tricks_won_by_team[1] == 8 else None)

        result = compute_donne_score(
            contract=contract,
            trick_points=trick_points,
            last_trick_winner=last_trick_winner,
            capot_team=capot_team,
            belote_team=None,
            belote_points=bonuses,
        )
        log.result = result

        ctx.last_donne_result = result
        ctx.phase = "donne_end"
        ctx.hands = {p: [] for p in PLAYER_SEATS}
        return log


class GameSession:
    """Pilote une NetworkGame pour un salon donné, et diffuse l'état à tous les sockets connectés."""

    def __init__(self, room, target_score: int, bot_ids: dict | None = None):
        self.room = room
        self.ctx = GameContext()
        # Identifiant stable de la partie, diffusé avec l'état : il sert de
        # clé anti-doublon pour l'historique enregistré par un compte connecté.
        self.game_id = uuid.uuid4().hex
        self.started_at = datetime.now(timezone.utc).isoformat()
        self._export_deals = []
        self._export_finished = False
        self._export_winner = None
        self.finished = False
        self.winner_team = None
        self._stop = False
        self._lock = threading.Lock()
        self._pending_event: threading.Event | None = None
        self._pending_seat = None
        self._pending_kind = None
        self._pending_choice = None
        self._recap_closed = threading.Event()
        self._recap_pending_seats = set()
        self._recap_accepting = False
        # Mode entraînement : rejouer la manche avec les mêmes cartes.
        self._at_recap = False
        self._replay_requested = False
        self._replay_deal = None
        self._final_broadcasted = False
        # Toute diffusion est sérialisée et numérotée : même si un gestionnaire
        # Socket.IO (reconnexion, dernier « Prêt »…) et le thread de jeu
        # diffusent en même temps, le client peut ignorer un état plus ancien
        # que celui déjà affiché.
        self._broadcast_lock = threading.RLock()
        self._state_seq = 0
        # Indice double-dummy du tour de carte courant (mode entraînement).
        # La clé identifie la position exacte ; tout résultat d'une clé périmée
        # est jeté et n'est jamais diffusé.
        self._hint_key = None
        self._hint_generation = 0
        self._hint_status = "none"
        self._hint_cards: list[str] = []
        # Quiz QCM du mode entraînement : état privé par siège à chaque pli
        # à partir du 3e. Les réponses restent confidentielles et ne sont
        # dévoilées qu'au bilan de fin de partie (_quiz_history).
        self._quiz: dict | None = None
        self._quiz_done = threading.Event()
        self._quiz_history: dict[int, list[dict]] = {
            seat: [] for seat in PLAYER_SEATS
        }

        # Réglages figés au démarrage : échiquier de temps (secondes, 0 =
        # illimité) et choix de bots — priorité à l'argument explicite, sinon
        # le sélecteur du lobby (room.bot_choices), sinon le défaut. Le temps
        # total est un budget par joueur, pour toute la partie, décompté
        # pendant la seule réflexion de ce joueur (enchères et cartes).
        self._timeout_bots: dict[int, Player] = {}   # bots de secours par siège humain
        self._clocks: dict[int, float] | None = None

        with room.lock:
            room_choices = dict(room.bot_choices)
            self.move_time_limit = int(room.move_time_limit or 0)
            self.total_time_limit = int(room.total_time_limit or 0)
            self.training_mode = bool(room.training_mode)
            # Jeu de cartes personnalisé figé au démarrage, uniquement en
            # mode entraînement ; sinon les cartes normales sont utilisées.
            self.training_deck = (room.training_deck_snapshot()
                                  if self.training_mode else None)
            self.training_deck_hints = bool(
                self.training_deck and room.training_deck_hints)
        if self.total_time_limit:
            self._clocks = {p: float(self.total_time_limit) for p in PLAYER_SEATS}
        if bot_ids:
            for key, bid in bot_ids.items():
                try:
                    seat = int(key)
                except (TypeError, ValueError):
                    continue
                if seat in PLAYER_SEATS and isinstance(bid, str):
                    room_choices[seat] = bid

        players = {}
        self.bot_profiles = {}
        for p in PLAYER_SEATS:
            seat = room.seats[p]
            if seat.occupied:
                players[p] = NetworkPlayer(p, self, seat.name)
            else:
                # Même identité dans le salon et à table : prénom, famille, version.
                bot_id = room_choices.get(p, DEFAULT_BOT_ID)
                players[p] = create_bot(bot_id, p, name=get_bot_name(bot_id, p))
                info = get_bot_info(bot_id if is_valid_bot(bot_id) else DEFAULT_BOT_ID)
                self.bot_profiles[p] = {"id": info["id"], "avatar": info["avatars"][p]}
        self.players = players
        self.game = NetworkGame(players, target_score=target_score, session=self)

    # --- cycle de vie -----------------------------------------------------

    def export_completed_game(self):
        """Instantané cohérent, disponible aussi après reconnexion, sans la donne en cours."""
        with self._lock:
            deals = list(self._export_deals)
            finished = self._export_finished
            winner = self._export_winner
        return {
            "format": "belote_coinchee.game", "schema_version": 1,
            "game_id": self.game_id, "started_at": self.started_at,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "status": "finished" if finished else "in_progress",
            "target_score": self.game.target_score,
            "time_control": {"move_seconds": self.move_time_limit,
                             "total_seconds": self.total_time_limit},
            "teams": {"0": [0, 2], "1": [1, 3]},
            "cumulative_scores": {
                str(team): sum(d["result"]["final_scores"].get(team, 0)
                               for d in deals if d["result"] is not None)
                for team in (0, 1)
            },
            "winner_team": winner,
            "deals": deals,
        }

    def run(self):
        try:
            while not self._stop:
                if self._replay_requested:
                    self._apply_replay()
                if self.game.finished:
                    break
                log = self.game.play_one_donne()
                if self._stop:
                    break
                if log.result is None:
                    continue
                if self.game.finished:
                    # Récapitulatif final : en entraînement, il reste ouvert
                    # pour permettre de rejouer la manche ou de retourner au salon.
                    if (self.training_mode and self._has_human_seat()
                            and self._wait_for_training_final()):
                        continue
                    break
                # Seules les donnes intermédiaires attendent « continuer ».
                self._wait_for_recap()
                self._recap_closed.clear()
        except Exception as exc:  # ne doit jamais planter le thread silencieusement
            self.ctx.phase = "error"
            self.ctx.error_message = str(exc)
            self.broadcast()
            raise
        finally:
            self.finished = self.game.finished
            self.winner_team = self.game.winner_team
            if self.finished:
                if not self._final_broadcasted:
                    self.ctx.phase = "game_end"
                    self.broadcast()
                    self._final_broadcasted = True
                offer_declaration(self)  # temporaire : voir declaration.py

    def stop(self):
        self._stop = True
        self._recap_closed.set()
        self._quiz_done.set()

    # --- Mode entraînement : rejouer la manche ----------------------------

    def _has_human_seat(self) -> bool:
        with self.room.lock:
            return any(self.room.seats[seat].occupied for seat in PLAYER_SEATS)

    def _wait_for_training_final(self) -> bool:
        """Attend « Rejouer la manche » ou « Retour au salon » sur le bilan final.

        Retourne True si le thread de jeu doit enchaîner sur le rejeu.
        """
        with self._lock:
            self.finished = True
            self.winner_team = self.game.winner_team
            self._at_recap = True
            self._recap_accepting = False
            self._recap_pending_seats.clear()
            self._replay_requested = False
            self._recap_closed.clear()
        self.ctx.phase = "game_end"
        self.broadcast()
        self._final_broadcasted = True
        self._recap_closed.wait()
        with self._lock:
            self._at_recap = False
            return bool(self._replay_requested and not self._stop)

    def request_replay(self, seat) -> bool:
        """Demande, en entraînement, de rejouer la dernière manche à l'identique."""
        if not self.training_mode or seat not in PLAYER_SEATS:
            return False
        with self.room.lock:
            if not self.room.seats[seat].occupied:
                return False
        with self._lock:
            if self._stop or not self._at_recap or not self.game.donne_logs:
                return False
            phase = self.ctx.phase
            # À la fin de la partie, attendre d'être réellement sur le bilan
            # final (game_end) plutôt que sur l'état donne_end transitoire que
            # le thread de jeu remplace aussitôt par _wait_for_training_final.
            if phase == "donne_end":
                if self.game.finished:
                    return False
            elif phase != "game_end":
                return False
            if self.game.donne_logs[-1].result is None:
                return False
            self._replay_requested = True
            self._at_recap = False
            self._recap_accepting = False
            self._recap_pending_seats.clear()
            self._recap_closed.set()
        return True

    def _apply_replay(self):
        """Annule le score et la trace de la dernière manche avant de la rejouer."""
        with self._lock:
            if not self.game.donne_logs:
                self._replay_requested = False
                return
            last_donne_number = self.ctx.donne_number
            last = self.game.donne_logs.pop()
            # Les questions de la manche annulée disparaissent aussi du bilan.
            for seat, entries in self._quiz_history.items():
                self._quiz_history[seat] = [
                    entry for entry in entries
                    if entry.get("deal_number") != last_donne_number
                ]
            if last.result is not None:
                for team, pts in last.result.final_scores.items():
                    self.game.cumulative_scores[team] -= pts
            if self._export_deals:
                self._export_deals.pop()
            self.game.finished = False
            self.game.winner_team = None
            self.finished = False
            self.winner_team = None
            self._final_broadcasted = False
            self._replay_deal = (
                last.dealer,
                {p: list(cards) for p, cards in last.initial_hands.items()},
            )
            self._replay_requested = False
        self._invalidate_training_hint()

    def _take_replay_deal(self):
        with self._lock:
            deal = self._replay_deal
            self._replay_deal = None
            return deal

    def accepts_takeovers(self) -> bool:
        """Vrai uniquement entre deux donnes : une donne en cours ne s'interrompt pas."""
        return not self.finished and not self._stop and self.ctx.phase == "donne_end"

    def apply_pending_takeovers(self):
        """Remplace les bots dont un spectateur a réservé le siège par un joueur web.

        Appelé au tout début d'une donne, avant la distribution. `players` est
        le dict partagé avec Game/Donne, donc la permutation est immédiatement
        vue par le moteur.
        """
        taken = self.room.apply_takeovers()
        if not taken:
            return
        with self._lock:
            for seat, _sid, name, _user_id in taken:
                self.players[seat] = NetworkPlayer(seat, self, name)
                # Le portrait du bot ne doit plus apparaître à table.
                self.bot_profiles.pop(seat, None)
                self.ctx.hand_suit_orders[seat] = []
        self.broadcast()

    def _wait_for_recap(self):
        with self._lock:
            pending = bool(self._recap_pending_seats)
        if not pending:
            return
        self._recap_closed.wait()
        with self._lock:
            self._recap_pending_seats.clear()
            self._recap_accepting = False
            self._at_recap = False

    def prepare_recap(self):
        with self.room.lock:
            board = self.room.seats.get("board")
            if board and board.occupied:
                pending = {"board"}
            else:
                pending = {
                    seat for seat in PLAYER_SEATS if self.room.seats[seat].occupied
                }
        with self._lock:
            self._recap_pending_seats = pending
            self._recap_accepting = bool(pending)
            self._at_recap = bool(pending)
            self._recap_closed.clear()
            if not pending:
                self._recap_closed.set()

    def dismiss_recap(self, seat):
        """Bascule l'état prêt / pas prêt d'un siège sur le récapitulatif.

        Quand tous les sièges occupés sont prêts, la donne suivante démarre.
        Un siège peut repasser « pas prêt » tant que la donne suivante n'a pas
        commencé ; cela évite qu'un joueur qui a validé trop tôt bloque les
        autres et évite d'afficher le pli de la donne précédente avant que
        tout le monde soit prêt en même temps.
        """
        if self.ctx.phase != "donne_end" or self.game.finished:
            return
        with self._lock:
            if not self._recap_accepting:
                return
            if seat in self._recap_pending_seats:
                self._recap_pending_seats.remove(seat)  # le siège est prêt
            else:
                self._recap_pending_seats.add(seat)     # le siège n'est plus prêt
            all_ready = not self._recap_pending_seats
            if all_ready:
                # Geler le récapitulatif : le thread de jeu va diffuser l'état
                # complet de la donne suivante. Ne jamais rediffuser ici un
                # état donne_end (main vide) qui pourrait arriver après elle.
                self._recap_accepting = False
                self._at_recap = False
                self._recap_closed.set()
        if not all_ready:
            # Prévenir les autres joueurs du changement d'état de ce siège.
            self.broadcast()

    def _recap_pending_names(self):
        """{siège: prénom} des joueurs qui n'ont pas encore validé le récapitulatif."""
        if self.ctx.phase != "donne_end" or self.game.finished:
            return {}
        with self._lock:
            pending = sorted(
                self._recap_pending_seats,
                key=lambda seat: (1 if seat == "board" else 0, seat if isinstance(seat, int) else 0),
            )
        result = {}
        with self.room.lock:
            for seat in pending:
                slot = self.room.seats.get(seat)
                name = slot.name if slot is not None else None
                if not name:
                    name = "Plateau" if seat == "board" else "Joueur " + str(seat + 1)
                result[str(seat)] = name
        return result

    def sleep(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end and not self._stop:
            time.sleep(0.2)

    # --- échiquier de temps ------------------------------------------------

    def _turn_budget(self, seat: int) -> float | None:
        """Durée maximale d'attente autorisée pour le coup courant, None si illimité."""
        budget = float(self.move_time_limit) if self.move_time_limit else None
        if self._clocks is not None:
            remaining = max(0.0, self._clocks.get(seat, 0.0))
            budget = remaining if budget is None else min(budget, remaining)
        return budget

    def begin_turn(self, seat: int):
        """Fixe l'échéance du coup courant avant la diffusion de l'état.

        Seul un siège tenu par un humain est chronométré : un bot choisit sans
        attendre, et le décompte reprendra si un joueur reprend ce siège.
        En mode entraînement, lance aussi le précalcul privé de l'indice.
        """
        if not isinstance(self.players.get(seat), NetworkPlayer):
            self.ctx.turn_deadline = None
            self._invalidate_training_hint()
            return
        budget = self._turn_budget(seat)
        self.ctx.turn_deadline = time.time() + budget if budget is not None else None
        if self.ctx.waiting_kind == "card":
            self._prepare_training_hint(seat)
        else:
            self._invalidate_training_hint()

    # --- Mode entraînement : indice double-dummy ---------------------------

    def _invalidate_training_hint(self):
        with self._lock:
            self._hint_key = None
            self._hint_generation += 1
            self._hint_status = "none"
            self._hint_cards = []

    def _position_hint_key(self, seat, hands, trick, contract, legal):
        """Clé exacte de la position à évaluer (change dès qu'un coup est joué)."""
        return (
            self.game_id,
            self.ctx.donne_number,
            seat,
            contract.suit.name,
            bool(contract.is_capot),
            trick.leader,
            tuple((p, card_id(c)) for p, c in trick.plays),
            tuple(
                tuple(sorted(card_id(c) for c in hands.get(p, ())))
                for p in PLAYER_SEATS
            ),
            tuple(sorted(card_id(c) for c in (legal or ()))),
        )

    def _prepare_training_hint(self, seat: int):
        ctx = self.ctx
        if (not self.training_mode or ctx.waiting_kind != "card"
                or not isinstance(self.players.get(seat), NetworkPlayer)):
            self._invalidate_training_hint()
            return
        trick = ctx.current_trick
        bidding = ctx.bidding_state
        contract = (bidding.contract
                    if bidding and bidding.finished and bidding.contract else None)
        legal = list(ctx.pending_legal_cards or [])
        hands = {p: list(ctx.hands.get(p, [])) for p in PLAYER_SEATS}
        if trick is None or contract is None or not legal or not hands.get(seat):
            self._invalidate_training_hint()
            return
        key = self._position_hint_key(seat, hands, trick, contract, legal)
        with self._lock:
            if (self._hint_key == key
                    and self._hint_status in ("pending", "ready", "unavailable")):
                return
            self._hint_generation += 1
            generation = self._hint_generation
            self._hint_key = key
            self._hint_status = "pending"
            self._hint_cards = []
        threading.Thread(
            target=self._compute_training_hint,
            args=(key, generation, seat, hands, contract.suit,
                  bool(contract.is_capot), list(trick.plays), trick.leader, legal),
            daemon=True,
            name="belote-dd-hint",
        ).start()

    def _compute_training_hint(self, key, generation, seat, hands, atout,
                               is_capot, plays, leader, legal):
        try:
            best = solve_best_cards(hands, atout, plays=plays, leader=leader,
                                    legal_cards=legal, tricks_only=is_capot)
            cards = [card_id(card) for card in best]
            status = "ready" if cards else "unavailable"
        except Exception:
            logger.warning("Indice double-dummy indisponible.", exc_info=True)
            cards = []
            status = "unavailable"
        with self._lock:
            if self._hint_key != key or self._hint_generation != generation:
                return
            if self._stop or self.finished:
                return
            if (self.ctx.waiting_seat != seat or self.ctx.waiting_kind != "card"
                    or not isinstance(self.players.get(seat), NetworkPlayer)):
                return
            self._hint_status = status
            self._hint_cards = cards
        self.broadcast()

    def _training_hint_payload(self, seat: int, your_turn: bool):
        """Indice du joueur au trait uniquement ; jamais pour les autres sièges."""
        ctx = self.ctx
        if not self.training_mode or not your_turn or ctx.waiting_kind != "card":
            return None
        trick = ctx.current_trick
        bidding = ctx.bidding_state
        contract = (bidding.contract
                    if bidding and bidding.finished and bidding.contract else None)
        if trick is None or contract is None:
            return None
        hands = {p: ctx.hands.get(p, []) for p in PLAYER_SEATS}
        key = self._position_hint_key(seat, hands, trick, contract,
                                      ctx.pending_legal_cards or [])
        with self._lock:
            if self._hint_key != key:
                return {"status": "pending", "cards": []}
            status = self._hint_status
            cards = list(self._hint_cards) if status == "ready" else []
        return {"status": status, "cards": cards}

    # --- Mode entraînement : quiz QCM ---------------------------------------

    def is_training_quiz_checkpoint(self, tricks_played: int) -> bool:
        """Vrai après chacun des plis 3 à 7 (une question par pli au minimum)."""
        return is_quiz_checkpoint(tricks_played)

    def _quiz_human_seats(self) -> list[int]:
        return [seat for seat in PLAYER_SEATS
                if isinstance(self.players.get(seat), NetworkPlayer)]

    @staticmethod
    def _public_quiz_question(question) -> dict:
        """Partie d'une question visible avant la réponse (sans solution)."""
        return {
            "id": question.id,
            "category": question.category,
            "category_label": CATEGORY_LABELS.get(question.category, question.category),
            "prompt": question.prompt,
            "options": [{"key": option.key, "label": option.label}
                        for option in question.options],
        }

    @staticmethod
    def _quiz_summary_item(question, record) -> dict:
        option_key = record.get("option_key")
        skipped = bool(record.get("skipped"))
        is_correct = bool(record.get("correct"))
        return {
            "id": question.id,
            "category": question.category,
            "category_label": CATEGORY_LABELS.get(
                question.category, question.category),
            "prompt": question.prompt,
            "your_answer": (
                question.option_label(option_key) if option_key else None
            ),
            "skipped": skipped,
            "correct": is_correct,
            "correct_answer": " / ".join(question.correct_labels()),
            "explanation": question.explanation,
        }

    def run_training_quiz_checkpoint(self, hands, log, contract):
        """Pause le fil de jeu jusqu'aux réponses ou au passage de chaque humain."""
        if not self.training_mode:
            return
        seats = self._quiz_human_seats()
        if not seats:
            return
        snapshot_hands = {
            seat: tuple(hands.get(seat, ())) for seat in PLAYER_SEATS
        }
        tricks = tuple(tuple(trick) for trick in log.tricks)
        winners = tuple(log.trick_winners)
        announcements = tuple(dict(entry) for entry in self.ctx.belote_announcements)
        checkpoint = len(log.tricks)
        quiz_seats = {}
        for seat in seats:
            snapshot = QuizSnapshot(
                viewer=seat,
                hands=snapshot_hands,
                tricks=tricks,
                trick_winners=winners,
                atout=contract.suit,
                checkpoint=checkpoint,
                donne_number=self.ctx.donne_number,
                belote_announcements=announcements,
            )
            questions = build_quiz(snapshot)
            if not questions:
                continue
            quiz_seats[seat] = {
                "questions": questions,
                "index": 0,
                "records": [None] * len(questions),
                "finished": False,
                "donne_number": self.ctx.donne_number,
                "trick": checkpoint,
            }
        if not quiz_seats:
            return
        quiz_id = uuid.uuid4().hex
        with self._lock:
            self._quiz = {
                "id": quiz_id,
                "seats": quiz_seats,
                "remaining": set(quiz_seats),
            }
            self._quiz_done.clear()
        # Le pli vient d'être ramassé : aucun tour de carte ni horloge active.
        self.ctx.waiting_seat = None
        self.ctx.waiting_kind = None
        self.ctx.pending_legal_cards = None
        self.ctx.turn_deadline = None
        self._invalidate_training_hint()
        self.broadcast()
        while not self._stop:
            with self._lock:
                if self._quiz is None:
                    break
            self._quiz_done.wait(0.2)
        with self._lock:
            self._quiz = None

    def _training_quiz_payload(self, seat: int):
        """Question privée du siège, sans jamais révéler la bonne réponse."""
        with self._lock:
            quiz = self._quiz
            if not quiz:
                return None
            state = quiz["seats"].get(seat)
            if state is None or state["finished"]:
                return None
            quiz_id = quiz["id"]
            questions = state["questions"]
            index = state["index"]
            question = questions[index]
            total = len(questions)
            deal_number = state["donne_number"]
            trick = state["trick"]
        return {
            "quiz_id": quiz_id,
            "stage": "question",
            "index": min(index + 1, total),
            "total": total,
            "deal_number": deal_number,
            "trick": trick,
            "question": self._public_quiz_question(question),
        }

    def _record_quiz_result_locked(self, seat, quiz, state, question, record):
        """Enregistre une réponse ou un passage et passe à la suite sans corriger."""
        index = state["index"]
        state["records"][index] = record
        entry = self._quiz_summary_item(question, record)
        entry["deal_number"] = state["donne_number"]
        entry["trick"] = state["trick"]
        self._quiz_history.setdefault(seat, []).append(entry)
        if index + 1 < len(state["questions"]):
            state["index"] = index + 1
            return
        state["finished"] = True
        quiz["remaining"].discard(seat)
        if not quiz["remaining"]:
            self._quiz = None
            self._quiz_done.set()

    def submit_quiz_answer(self, seat, quiz_id, question_id, option_key) -> bool:
        with self._lock:
            quiz = self._quiz
            if not quiz or quiz["id"] != quiz_id:
                return False
            state = quiz["seats"].get(seat)
            if state is None or state["finished"]:
                return False
            question = state["questions"][state["index"]]
            if question.id != question_id:
                return False
            if option_key not in {option.key for option in question.options}:
                return False
            self._record_quiz_result_locked(seat, quiz, state, question, {
                "option_key": option_key,
                "correct": question.is_correct(option_key),
                "skipped": False,
            })
        self.broadcast()
        return True

    def skip_quiz(self, seat, quiz_id) -> bool:
        """Passe la question courante sans afficher la réponse ; le jeu continue."""
        with self._lock:
            quiz = self._quiz
            if not quiz or quiz["id"] != quiz_id:
                return False
            state = quiz["seats"].get(seat)
            if state is None or state["finished"]:
                return False
            question = state["questions"][state["index"]]
            self._record_quiz_result_locked(seat, quiz, state, question, {
                "option_key": None,
                "correct": False,
                "skipped": True,
            })
        self.broadcast()
        return True

    def _training_quiz_recap_payload(self, seat: int):
        """Bilan cumulé du quiz, révélé uniquement à la fin de la partie."""
        if not self.training_mode or self.ctx.phase != "game_end":
            return None
        if not isinstance(self.players.get(seat), NetworkPlayer):
            return None
        with self._lock:
            history = [dict(entry) for entry in self._quiz_history.get(seat, [])]
        if not history:
            return None
        correct_count = answered_count = skipped_count = 0
        for entry in history:
            if entry.get("skipped"):
                skipped_count += 1
            else:
                answered_count += 1
                if entry.get("correct"):
                    correct_count += 1
        return {
            "items": history,
            "score": {
                "correct": correct_count,
                "answered": answered_count,
                "skipped": skipped_count,
                "total": len(history),
            },
            "total": len(history),
        }

    def arm_fallback_bots(self):
        """Prépare, pour chaque siège humain, le bot de secours du temps par coup.

        Créés en tête de donne, ils reçoivent donc les mêmes notifications que
        les joueurs en place (contrat, plis joués) et jouent un jeu cohérent.
        """
        if not self.move_time_limit and self._clocks is None:
            self._timeout_bots = {}
            return
        for seat, player in self.players.items():
            if isinstance(player, NetworkPlayer) and seat not in self._timeout_bots:
                self._timeout_bots[seat] = self._new_fallback_bot(seat)

    def notify_players(self, method: str, *args):
        """Informe les joueurs en place ET les bots de secours d'un événement de donne."""
        for player in list(self.players.values()):
            getattr(player, method)(*args)
        for bot in self._timeout_bots.values():
            getattr(bot, method)(*args)

    def _consume_clock(self, seat: int, elapsed: float) -> None:
        """Retire au budget total d'un joueur le temps qu'il vient de réfléchir."""
        if self._clocks is not None and seat in self._clocks:
            self._clocks[seat] = max(0.0, self._clocks[seat] - max(0.0, elapsed))

    @staticmethod
    def _new_fallback_bot(seat: int) -> Player:
        return create_bot(DEFAULT_BOT_ID, seat, name=get_bot_name(DEFAULT_BOT_ID, seat))

    def _forced_choice(self, seat: int, kind: str, elapsed: float):
        """Coup joué par le bot de secours quand le temps d'un joueur est épuisé."""
        self._consume_clock(seat, elapsed)
        if self._clocks is not None and self._clocks.get(seat, 0.0) <= 0:
            self._kick_seat(seat)
        bot = self._timeout_bots.get(seat) or self.players[seat]
        if kind == "bid":
            legal = self.ctx.pending_legal_bid or []
            action = bot.choose_bid(self.ctx.hands.get(seat, []), self.ctx.bidding_state, legal)
            return action if action in legal else legal[0]
        legal = self.ctx.pending_legal_cards or []
        card = bot.choose_card(self.ctx.hands.get(seat, []), self.ctx.current_trick, legal)
        return card if card in legal else legal[0]

    def _kick_seat(self, seat: int):
        """Le temps total d'un joueur est épuisé : le bot par défaut prend sa place.

        Le joueur est dépossédé de son siège (il redevient spectateur) et le
        bot promu conserve la mémoire de la donne via ses notifications.
        """
        bot = self._timeout_bots.pop(seat, None)
        if bot is None:
            bot = self._new_fallback_bot(seat)
        name = self.players[seat].name if seat in self.players else "Joueur"
        self.players[seat] = bot
        self.ctx.hand_suit_orders[seat] = []
        info = get_bot_info(DEFAULT_BOT_ID)
        self.bot_profiles[seat] = {"id": info["id"], "avatar": info["avatars"][seat]}
        if self._clocks is not None:
            self._clocks[seat] = 0.0
        sid = self.room.release_seat_to_bot(seat, DEFAULT_BOT_ID)
        socketio.emit(
            "error_message",
            {"message": f"⏱ {name} a épuisé son temps : {bot.name} prend sa place à table."},
            room=self.room.code,
        )
        if sid is not None:
            socketio.emit(
                "seat_lost",
                {"code": self.room.code,
                 "message": "⏱ Ton temps total est écoulé : tu passes spectateur, "
                            f"le bot {bot.name} finit la partie à ta place."},
                to=sid,
            )
        self.broadcast()

    # --- réception des choix humains --------------------------------------

    def _wait_for_choice(self, seat: int, kind: str):
        event = threading.Event()
        deadline = self.ctx.turn_deadline
        if deadline is None:
            budget = self._turn_budget(seat)
            deadline = time.time() + budget if budget is not None else None
        start = time.time()
        with self._lock:
            self._pending_event = event
            self._pending_seat = seat
            self._pending_kind = kind
            self._pending_choice = None
        if deadline is None:
            event.wait()
        else:
            event.wait(max(0.0, deadline - time.time()))
        elapsed = time.time() - start
        with self._lock:
            choice = self._pending_choice
            if self._pending_event is event:
                self._pending_event = None
        self.ctx.turn_deadline = None
        if choice is not None:
            self._consume_clock(seat, elapsed)
            return choice
        # Temps par coup épuisé : le bot de secours choisit à la place du joueur.
        sid = self.room.sid_of_seat(seat)
        if sid:
            socketio.emit(
                "error_message",
                {"message": "⏱ Temps écoulé : le bot a joué ce coup à ta place."},
                to=sid,
            )
        return self._forced_choice(seat, kind, elapsed)

    def submit_bid(self, seat: int, index: int) -> bool:
        with self._lock:
            if self._pending_seat != seat or self._pending_kind != "bid" or self._pending_event is None:
                return False
            legal = self.ctx.pending_legal_bid or []
            if not (0 <= index < len(legal)):
                return False
            self._pending_choice = legal[index]
            ev = self._pending_event
            self._pending_event = None
        ev.set()
        return True

    def submit_card(self, seat: int, card_id: str) -> bool:
        with self._lock:
            if self._pending_seat != seat or self._pending_kind != "card" or self._pending_event is None:
                return False
            legal = self.ctx.pending_legal_cards or []
            card = card_from_id(card_id, legal)
            if card is None:
                return False
            self._pending_choice = card
            ev = self._pending_event
            self._pending_event = None
        ev.set()
        return True

    # --- diffusion de l'état -----------------------------------------------

    def _contract_dict(self):
        bs = self.ctx.bidding_state
        contract = bs.contract if bs else None
        if not contract:
            return None
        return {
            "player": contract.player,
            "team": contract.team,
            "points": contract.points,
            "suit": contract.suit.name,
            "symbol": contract.suit.symbol(),
            "is_capot": contract.is_capot,
            "coinche_state": contract.coinche_state.name,
        }

    def _bidding_history(self):
        bs = self.ctx.bidding_state
        if not bs:
            return []
        return [
            {
                "seat": p,
                "label": repr(a),
                "type": a.type.name,
                "suit": a.suit.name if a.suit else None,
            }
            for p, a in bs.history
        ]

    def _trick_plays_dict(self, plays):
        if not plays:
            return []
        return [{"seat": p, "card": card_to_dict(c)} for p, c in plays]

    def _result_dict(self):
        r = self.ctx.last_donne_result
        if r is None:
            return None
        from belote.scoring import BELOTE_BONUS, DIX_DE_DER_CAPOT, DIX_DE_DER_NORMAL
        dix_value = DIX_DE_DER_CAPOT if r.capot_team is not None else DIX_DE_DER_NORMAL
        totals = dict(r.total_points) if r.total_points is not None else {}
        if not totals:
            # Repli pour d'anciens objets sans total_points : plis + dix + belote.
            totals = {}
            for team in (0, 1):
                t = r.raw_points.get(team, 0)
                if r.dix_de_der_team == team:
                    t += dix_value
                if r.belote_team == team:
                    t += BELOTE_BONUS
                totals[team] = t
        return {
            "preneur_team": r.preneur_team,
            "defense_team": r.defense_team,
            "contract_reached": r.contract_reached,
            "final_scores": {"0": r.final_scores.get(0, 0), "1": r.final_scores.get(1, 0)},
            "raw_points": {"0": r.raw_points.get(0, 0), "1": r.raw_points.get(1, 0)},
            "capot_team": r.capot_team,
            "belote_team": r.belote_team,
            "belote_points": {str(t): (r.belote_points.get(t, 0) if r.belote_points is not None else
                                      BELOTE_BONUS if r.belote_team == t else 0) for t in (0, 1)},
            "dix_de_der_team": r.dix_de_der_team,
            "dix_de_der_value": dix_value,
            "belote_bonus": BELOTE_BONUS,
            "total_points": {"0": totals.get(0, 0), "1": totals.get(1, 0)},
        }

    @staticmethod
    def _review_tricks(log):
        totals = {0: 0, 1: 0}
        belotes = find_belotes(log.initial_hands, log.contract.suit)
        announced = set()
        history = []
        for index, (plays, winner) in enumerate(zip(log.tricks, log.trick_winners)):
            points = sum(card.points(log.contract.suit) for _, card in plays)
            totals[team_of(winner)] += points
            for seat, card in plays:
                if (belotes.get(card.suit) == seat and card.rank in (Rank.ROI, Rank.DAME)
                        and card.suit not in announced):
                    totals[team_of(seat)] += BELOTE_BONUS
                    announced.add(card.suit)
            if index == len(log.tricks) - 1:
                totals[team_of(winner)] += (DIX_DE_DER_CAPOT if log.result.capot_team is not None
                                            else DIX_DE_DER_NORMAL)
            history.append({
                "plays": [{"seat": seat, "card": card_to_dict(card)} for seat, card in plays],
                "winner": winner,
                "points": points,
                "team_points": {str(t): totals[t] for t in (0, 1)},
            })
        return history

    def _completed_deals(self):
        # Reveal initial hands only at a recap, never while a deal is in play.
        if self.ctx.phase not in ("donne_end", "game_end"):
            return []
        return [
            {
                "number": number,
                "dealer": log.dealer,
                "first_player": (log.dealer + 1) % 4,
                "contract": {
                    "player": log.contract.player,
                    "team": log.contract.team,
                    "points": log.contract.points,
                    "suit": log.contract.suit.name,
                    "symbol": log.contract.suit.symbol(),
                    "is_capot": log.contract.is_capot,
                    "coinche_state": log.contract.coinche_state.name,
                    "coinche_by_team": log.contract.coinche_by_team,
                },
                "bidding_history": [
                    {"seat": seat, **bid_action_to_dict(action, index)}
                    for index, (seat, action) in enumerate(log.bidding_history)
                ],
                "hands": {
                    str(seat): [card_to_dict(card) for card in sorted_hand(hand, log.contract.suit)]
                    for seat, hand in log.initial_hands.items()
                },
                "tricks": self._review_tricks(log),
                "claimed": log.claim is not None,
                # Résumé compact de la donne pour la fiche de profil ; le
                # calcul des règles reste dans belote/scoring.py.
                "result": self._deal_result_summary(log),
            }
            for number, log in enumerate(self.game.donne_logs, 1)
            if log.result is not None and log.contract is not None
        ]

    @staticmethod
    def _deal_result_summary(log):
        """Résultat exact et compact d'une donne terminée (statistiques du profil).

        Recopie le résultat déjà calculé par compute_donne_score : aucune règle
        de score n'est réimplémentée ici.
        """
        result = log.result
        contract = log.contract
        totals = result.total_points or {}
        tricks_won = {0: 0, 1: 0}
        for winner in log.trick_winners:
            tricks_won[winner % 2] += 1
        return {
            "declarer_seat": contract.player,
            "declarer_team": result.preneur_team,
            "points": contract.points,
            "amount": contract.contract_amount(),
            "capot": contract.is_capot,
            "coinche": contract.coinche_state.name,
            "coinche_by_team": contract.coinche_by_team,
            "success": result.contract_reached,
            "team_points": {str(t): totals.get(t, 0) for t in (0, 1)},
            "scores": {str(t): result.final_scores.get(t, 0) for t in (0, 1)},
            "tricks_won": {str(t): tricks_won[t] for t in (0, 1)},
        }

    def _clocks_dict(self):
        """Temps total restant, pour les seuls sièges tenus par un humain."""
        if self._clocks is None:
            return None
        with self._lock:
            return {
                str(seat): round(max(0.0, self._clocks.get(seat, 0.0)), 1)
                for seat, player in self.players.items()
                if isinstance(player, NetworkPlayer)
            }

    def _build_common(self):
        ctx = self.ctx
        board_seat = self.room.seats.get("board")
        with self.room.lock:
            seat_accounts = {
                str(seat): (self.room.seats[seat].user_id
                            if self.room.seats[seat].occupied else None)
                for seat in PLAYER_SEATS
            }
        # Each pair has its OWN disclosure boundary: announcing hearts must
        # not leak a still-hidden spade pair in TA.
        announced_suits = {entry.get("suit") for entry in ctx.belote_announcements}
        visible_belotes = {s: p for s, p in ctx.belotes.items()
                           if s.name in announced_suits or ctx.last_donne_result is not None}
        visible_bonuses = belote_points_by_team(visible_belotes)
        visible_teams = [t for t in (0, 1) if visible_bonuses[t]]
        return {
            "code": self.room.code,
            "game_id": self.game_id,
            "phase": ctx.phase,
            "error_message": ctx.error_message,
            "dealer": ctx.dealer,
            "donne_number": ctx.donne_number,
            "target_score": self.game.target_score,
            "training_mode": self.training_mode,
            "training_deck_id": self.training_deck["id"] if self.training_deck else None,
            "training_deck_hints": self.training_deck_hints,
            "cumulative_scores": {
                "0": self.game.cumulative_scores.get(0, 0),
                "1": self.game.cumulative_scores.get(1, 0),
            },
            "seats_names": {
                str(k): (
                    self.players[k].name if k in self.players
                    else self.room.seats[k].name
                ) for k in (0, 1, 2, 3)
            },
            "board_present": bool(board_seat and board_seat.occupied),
            "bot_profiles": {str(seat): dict(profile) for seat, profile in self.bot_profiles.items()},
            # UUID de compte Supabase par siège humain (None pour un invité
            # ou un siège tenu par un bot) : sert au classement BeloElo.
            "seat_accounts": seat_accounts,
            # Spectateurs présents et sièges de bot promis à un spectateur.
            "spectator_count": self.room.spectator_count(),
            "pending_takeovers": {str(seat): name for seat, name
                                  in self.room.pending_takeovers_snapshot().items()},
            "waiting_seat": ctx.waiting_seat,
            "waiting_kind": ctx.waiting_kind,
            "waiting_seat_name": (
                self.room.seats[ctx.waiting_seat].name if ctx.waiting_seat is not None else None
            ),
            "recap_pending": self._recap_pending_names(),
            # Échiquier de temps de la salle : secondes, 0 = illimité. `clocks`
            # ne contient que les sièges humains ; `turn_deadline` est un
            # instant serveur (voir `server_time` pour en dériver le décompte).
            "time_control": {"move_seconds": self.move_time_limit,
                              "total_seconds": self.total_time_limit},
            "clocks": self._clocks_dict(),
            "turn_deadline": ctx.turn_deadline,
            "server_time": time.time(),
            "contract": self._contract_dict(),
            "bidding_history": self._bidding_history(),
            "current_trick": self._trick_plays_dict(ctx.current_trick.plays if ctx.current_trick else []),
            "completed_trick": self._trick_plays_dict(ctx.completed_trick_cards),
            "last_trick_winner_seat": ctx.last_trick_winner_seat,
            "last_completed_trick": self._trick_plays_dict(ctx.last_completed_trick),
            "last_completed_trick_winner_seat": ctx.last_completed_trick_winner_seat,
            "hand_counts": {str(p): len(ctx.hands.get(p, [])) for p in PLAYER_SEATS},
            "tricks_won_this_donne": {
                "0": ctx.tricks_won_this_donne.get(0, 0),
                "1": ctx.tricks_won_this_donne.get(1, 0),
            },
            "belote_team": visible_teams[0] if len(visible_teams) == 1 else None,
            "belote_holder_seat": next(iter(visible_belotes.values())) if len(visible_belotes) == 1 else None,
            "belote_points": {str(t): visible_bonuses[t] for t in (0, 1)},
            "belote_announcements": list(ctx.belote_announcements),
            "last_donne_result": self._result_dict(),
            "completed_deals": self._completed_deals(),
            "claim": ctx.claim,
            "score_history": [
                {
                    "0": log.result.final_scores.get(0, 0),
                    "1": log.result.final_scores.get(1, 0),
                }
                for log in self.game.donne_logs
                if log.result is not None
            ],
            "game_over": self.finished,
            "final_donne": self.game.finished,
            "winner_team": self.game.winner_team,
        }

    def _sorted_display_hand(self, seat, hand, atout):
        with self._lock:
            ordered = sorted_hand(hand, atout, self.ctx.hand_suit_orders[seat])
            self.ctx.hand_suit_orders[seat] = list(dict.fromkeys(card.suit for card in ordered))
        return ordered

    def _build_for_player(self, common: dict, seat: int) -> dict:
        payload = dict(common)
        ctx = self.ctx
        your_turn = ctx.waiting_seat == seat
        bidding = ctx.bidding_state
        atout = bidding.contract.suit if bidding and bidding.finished and bidding.contract else None
        payload.update({
            "your_seat": seat,
            "your_hand": [card_to_dict(c) for c in
                          self._sorted_display_hand(seat, ctx.hands.get(seat, []), atout)],
            "your_turn": your_turn,
            "legal_bid_actions": (
                [bid_action_to_dict(a, i) for i, a in enumerate(ctx.pending_legal_bid)]
                if your_turn and ctx.waiting_kind == "bid" and ctx.pending_legal_bid else []
            ),
            "legal_card_ids": (
                [card_id(c) for c in ctx.pending_legal_cards]
                if your_turn and ctx.waiting_kind == "card" and ctx.pending_legal_cards else []
            ),
        })
        hint = self._training_hint_payload(seat, your_turn)
        if hint is not None:
            payload["training_hint"] = hint
        quiz = self._training_quiz_payload(seat)
        if quiz is not None:
            payload["training_quiz"] = quiz
        quiz_recap = self._training_quiz_recap_payload(seat)
        if quiz_recap is not None:
            payload["training_quiz_recap"] = quiz_recap
        return payload

    def broadcast(self):
        # Sérialisé : l'ordre d'émission suit l'ordre des numéros d'état, et un
        # état construit par un autre thread ne peut pas écraser un état plus
        # récent côté client.
        with self._broadcast_lock:
            self._state_seq += 1
            common = self._build_common()
            common["state_seq"] = self._state_seq
            with self.room.lock:
                seats_snapshot = {k: (v.sid, v.name) for k, v in self.room.seats.items()}
                seated_sids = {sid for sid, _name in seats_snapshot.values() if sid}
                # Un spectateur qui aurait repris un siège n'est plus spectateur.
                spectator_sids = [sid for sid in self.room.spectators if sid not in seated_sids]

            for seat in PLAYER_SEATS:
                sid, _name = seats_snapshot[seat]
                if sid:
                    socketio.emit("state_update", self._build_for_player(common, seat), to=sid)

            board_sid, _ = seats_snapshot["board"]
            if board_sid:
                payload = dict(common)
                payload.update({
                    "your_seat": "board", "your_hand": [], "your_turn": False,
                    "legal_bid_actions": [], "legal_card_ids": [],
                })
                socketio.emit("state_update", payload, to=board_sid)

            # Spectateurs : la table publique, sans main ni aucune action possible.
            if spectator_sids:
                payload = dict(common)
                payload.update({
                    "your_seat": "spectator", "your_hand": [], "your_turn": False,
                    "legal_bid_actions": [], "legal_card_ids": [],
                })
                for sid in spectator_sids:
                    socketio.emit("state_update", payload, to=sid)

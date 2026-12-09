"""Keep short, visible skill notices while the board solver is busy."""

from collections import deque
from threading import Condition, Event, Thread
from time import monotonic

from PIL import Image

from . import purchase_buffer, settlement_capture, vision, ye_screen
from .ye_delta import BannerBoard
from .ye_bridge import RoundBridge


class SkillSignals:
    """Require two distinct captures for a role, turn or announced category."""

    def __init__(self):
        self.previous = {}
        self.at = float("-inf")
        self.sent_role = False
        self.last_turn = 0
        self.notices = set()
        self.singles = set()
        self.activations = set()
        self.last_delta = {}
        self.pending_delta = {}

    def observe(self, reading, at):
        prev = self.previous if 0 < at-self.at <= 1.6 else {}
        self.previous, self.at = reading, at
        output = {}
        evidence = ("hud","skill_banner")
        if (not self.sent_role and reading.get("hero")==prev.get("hero")=="ye_shunguang"
                and reading.get("role_evidence") in evidence and prev.get("role_evidence") in evidence):
            self.sent_role = output["hero"] = True
        turn = reading.get("round")
        if type(turn) is int and turn == prev.get("round") and self.last_turn < turn <= 4:
            self.last_turn = output["round"] = turn
        if (reading.get("activation") and prev.get("activation") and turn==prev.get("round")
                and turn in (1,2,3) and turn not in self.activations):
            self.activations.add(turn)
            output["activation"] = turn
        key = tuple(reading.get(k) for k in ("notice_round","category","source"))
        if (type(key[0]) is int and 1 <= key[0] <= 3 and key[1] in vision.ALIASES
                and key[2] in ("announcement","record","board_activation") and key not in self.notices):
            same = key == tuple(prev.get(k) for k in ("notice_round","category","source"))
            if key[2] == "board_activation":
                same = same and bool(reading.get("anchors")) and reading["anchors"] == prev.get("anchors")
            if same or key not in self.singles:
                output.update(notice_round=key[0],category=key[1],source=key[2],raw=reading.get("raw",""),confirmed=same)
                (self.notices if same else self.singles).add(key)
        items = reading.get("delta_items")
        skill_round = reading.get("delta_round")
        if items and skill_round in (1,2,3):
            self.pending_delta[skill_round] = (items,reading.get("delta_fields",()),reading.get("delta_source",""),
                                              reading.get("delta_before"),reading.get("delta_after",at))
        if self.sent_role or reading.get("owner_confirmed"):
            # BannerBoard already corroborated each change in separate captures.
            for n in sorted(self.pending_delta):
                if n > self.last_turn:
                    break
                stable,fields,source,before,after = self.pending_delta.pop(n)
                if (stable,fields) != self.last_delta.get(n):
                    self.last_delta[n] = (stable,fields)
                    output.update(delta_items=stable,delta_round=n,delta_fields=fields,delta_source=source,
                                  delta_before=before,delta_after=after)
                    break
        return output


class ScreenBuffer:
    """One capture source, a full-resolution latest frame and bounded local OCR backlog."""

    def __init__(self, grab, profile, match, *, confirmed_hero=False, templates=None, on_sample=None):
        self.grab, self.profile, self.match = grab,profile,match
        self.confirmed_hero = confirmed_hero
        self.templates = templates
        self.on_sample = on_sample
        self.condition = Condition()
        self.stop = Event()
        self.latest = (0,0,None)
        self.samples = deque(maxlen=16)
        self.settlements = deque(maxlen=2)
        self.purchases = purchase_buffer.PurchaseBuffer()
        self.events = deque(maxlen=40)
        self.error = None
        self.threads = [Thread(target=self._run,args=(job,),daemon=True) for job in (self._capture,self._recognize)]
        for thread in self.threads:
            thread.start()

    def _run(self, job):
        try:
            job()
        except Exception as exc:
            with self.condition:
                self.error = exc
                self.condition.notify_all()

    def reset(self, match):
        with self.condition:
            self.match = match
            self.confirmed_hero = False
            self.latest = (self.latest[0]+1,monotonic(),None)
            self.samples.clear()
            self.settlements.clear()
            self.purchases = purchase_buffer.PurchaseBuffer()
            self.events.clear()
            self.condition.notify_all()

    def confirm_hero(self, match):
        with self.condition:
            if match == self.match:
                self.confirmed_hero = True

    def _capture(self):
        while not self.stop.is_set():
            with self.condition:
                match = self.match
            image = self.grab()
            at = monotonic()
            small = image
            if image is not None and image.width > 1600:
                small = image.resize((1600,round(1600*image.height/image.width)),Image.Resampling.BILINEAR)
            card = purchase_buffer.sample(small,at,self.profile,image,all_stages=True)
            finished = small is not None and (card is None or card.phase != "purchase") and settlement_capture.locate_final_value(small)
            if self.on_sample:
                self.on_sample(match,at,image,small,card,finished,self.confirmed_hero)
            with self.condition:
                if self.match == match:
                    self.purchases.observe(None if finished else card)
                    self.latest = (self.latest[0]+1,at,image)
                    if finished:
                        self.settlements.append(self.latest)
                    self.samples.append((match,at,small,card is not None))
                    self.condition.notify_all()
            self.stop.wait(.16)

    def _recognize(self):
        current = None
        while not self.stop.is_set():
            with self.condition:
                self.condition.wait_for(lambda: self.samples or self.stop.is_set())
                if self.stop.is_set():
                    return
                match,at,image,has_card_panel = self.samples.popleft()
                confirmed = self.confirmed_hero
            if current != match:
                reader, tracker = ye_screen.ScreenReader(self.profile), SkillSignals()
                previous_board = None
                board = BannerBoard(self.profile,self.templates)
                bridge = RoundBridge(self.profile,self.templates)
                current = match
            phase = vision.pictured_phase(vision.phase_crop(image)) if image is not None else ""
            if phase == "purchase" and not has_card_panel:
                phase = "transition"
            reading = reader.observe(image,known_game_phase=phase,confirmed_hero=confirmed or tracker.sent_role) if image is not None else {}
            reading["owner_confirmed"] = confirmed or tracker.sent_role
            board.observe(image,reading,phase,at)
            bridge.observe(image,reading,phase,at)
            event = tracker.observe(reading,at)
            if event:
                if (event.get("delta_items") and previous_board and event.get("delta_after")==at
                        and phase=="purchase" and reading.get("round")==event["delta_round"]
                        and previous_board[0]==event["delta_round"] and 0<at-previous_board[1]<=.9):
                    event["previous_board_image"] = previous_board[2]
                with self.condition:
                    if match == self.match:
                        if event.get("hero"):
                            self.confirmed_hero=True
                        self.events.append((at,event,image))
            previous_board = (reading.get("round"),at,image) if phase=="purchase" else None

    def get(self, after):
        with self.condition:
            self.condition.wait_for(lambda:self.latest[0]>after or self.error or self.stop.is_set(),timeout=1)
            if self.error:
                raise self.error
            for saved in self.settlements:
                if saved[0] > after:
                    return saved
            seq,at,image = self.latest
            return seq,at,image if seq>after else None

    def signals(self, until):
        with self.condition:
            found = []
            while self.events and self.events[0][0] <= until:
                found.append(self.events.popleft())
            return found

    def settlement_image(self, after):
        with self.condition:
            if self.settlements and self.settlements[-1][0] > after:
                return self.settlements[-1][2]
            return None

    def purchase_events(self, until, *, flush=False):
        with self.condition:
            if flush:
                self.purchases.flush()
            return self.purchases.take(until)

    def close(self):
        self.stop.set()
        with self.condition:
            self.condition.notify_all()
        for thread in self.threads:
            thread.join(timeout=1)

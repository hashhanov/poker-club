import random, asyncio, json, os
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

app = FastAPI()
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

SUITS = ['♠', '♥', '♦', '♣']
RANKS = ['6', '7', '8', '9', '10', 'J', 'Q', 'K', 'A']
TRUMP = '♥'

FULL_SCHEDULE = (
    [{'cards': 1, 'type': 'normal', 'label': '1'}] * 4 +
    [{'cards': c, 'type': 'normal', 'label': str(c)} for c in range(2, 9)] +
    [{'cards': 9, 'type': 'normal', 'label': '9'}] * 4 +
    [{'cards': 9, 'type': 'dark',   'label': '9 Тёмн.'}] * 4 +
    [{'cards': 9, 'type': 'gold',   'label': '9 Золот.'}] * 4
)

def fmt_score(val):
    val = round(float(val), 2)
    return int(val) if val.is_integer() else val

def get_custom_assets():
    return {
        "has_table": os.path.exists(os.path.join(STATIC_DIR, "table.jpg")),
        "has_back": os.path.exists(os.path.join(STATIC_DIR, "back.png")),
        "has_icon": os.path.exists(os.path.join(STATIC_DIR, "icon.png"))
    }

class Room:
    def __init__(self, schedule):
        self.schedule = schedule
        self.players = []
        self.connections = {}
        self.round_idx = 0
        self.dealer_idx = 0
        self.turn_idx = 0
        self.table = []
        self.state = "WAITING"

    def is_joker(self, card):
        return card['suit'] == '♠' and card['rank'] == '7'

    def add_player(self, pid, name, ws=None, is_bot=False, avatar="", neon="gold", wins=0, games=0):
        if len(self.players) < 4:
            self.players.append({
                "id": pid, "name": name, "is_bot": is_bot,
                "avatar": avatar, "neon": neon, "wins": wins, "games": games,
                "hand": [], "bid": None, "tricks": 0, "score": 0, "history": []
            })
            if ws:
                self.connections[pid] = ws

    def fill_bots(self):
        bots = [
            ("Бот Игорь", "pink", 14, 42),
            ("Бот Анна", "cyan", 19, 51),
            ("Бот Макс", "green", 8, 29)
        ]
        while len(self.players) < 4 and bots:
            bname, bneon, bwins, bgames = bots.pop(0)
            self.add_player(f"bot_{random.randint(100, 999)}", bname, is_bot=True, neon=bneon, wins=bwins, games=bgames)
        if len(self.players) == 4 and self.state == "WAITING":
            self.start_round()

    def start_round(self):
        if self.round_idx >= len(self.schedule):
            self.state = "FINISHED"
            return
        rnd = self.schedule[self.round_idx]
        deck = [{"suit": s, "rank": r, "power": i} for s in SUITS for i, r in enumerate(RANKS)]
        random.shuffle(deck)
        for p in self.players:
            p['hand'] = sorted([deck.pop() for _ in range(rnd['cards'])], key=lambda c: (SUITS.index(c['suit']), c['power']))
            p['bid'] = None
            p['tricks'] = 0
        self.table = []
        self.turn_idx = (self.dealer_idx + 1) % 4
        self.state = "PLAYING" if rnd['type'] == 'gold' else "BIDDING"

    def valid_move(self, hand, card):
        if not self.table:
            return True
        first_card = next(iter(self.table))['card']
        lead = TRUMP if self.is_joker(first_card) else first_card['suit']
        if any(c['suit'] == lead and not self.is_joker(c) for c in hand):
            return card['suit'] == lead and not self.is_joker(card)
        if any(c['suit'] == TRUMP or self.is_joker(c) for c in hand):
            return card['suit'] == TRUMP or self.is_joker(card)
        return True
    def make_bid(self, pid, amount):
        if self.state != "BIDDING" or self.players[self.turn_idx]['id'] != pid:
            return False
        rnd = self.schedule[self.round_idx]
        if rnd['type'] == 'dark':
            if amount not in (0, 3):
                return False
        else:
            if not (0 <= amount <= rnd['cards']):
                return False
        self.players[self.turn_idx]['bid'] = amount
        self.turn_idx = (self.turn_idx + 1) % 4
        if all(p['bid'] is not None for p in self.players):
            self.state = "PLAYING"
            self.turn_idx = (self.dealer_idx + 1) % 4
        return True

    def play_card(self, pid, suit, rank):
        if self.state != "PLAYING" or self.players[self.turn_idx]['id'] != pid:
            return False
        p = self.players[self.turn_idx]
        card = next((c for c in p['hand'] if c['suit'] == suit and c['rank'] == rank), None)
        if not card or not self.valid_move(p['hand'], card):
            return False
        p['hand'].remove(card)
        self.table.append({"pid": pid, "card": card})
        self.turn_idx = (self.turn_idx + 1) % 4
        return True

    def resolve_trick(self):
        win = next(iter(self.table))
        for item in self.table[1:]:
            c, w = item['card'], win['card']
            if self.is_joker(c):
                win = item
            elif not self.is_joker(w):
                if (c['suit'] == TRUMP and w['suit'] != TRUMP) or (c['suit'] == w['suit'] and c['power'] > w['power']):
                    win = item
        w_idx = next(i for i, p in enumerate(self.players) if p['id'] == win['pid'])
        self.players[w_idx]['tricks'] += 1
        self.table = []
        self.turn_idx = w_idx
        if len(next(iter(self.players))['hand']) == 0:
            self.finish_round()
        else:
            self.state = "PLAYING"

    def finish_round(self):
        rtype = self.schedule[self.round_idx]['type']
        for p in self.players:
            if rtype == 'gold':
                pts = p['tricks'] * 2
            elif p['bid'] == 0:
                pts = 0.5 if p['tricks'] == 0 else p['tricks'] * 0.1
            elif p['tricks'] == p['bid']:
                pts = p['bid']
            elif p['tricks'] > p['bid']:
                pts = p['tricks'] * 0.1
            else:
                pts = -(p['bid'] - p['tricks'])

            p['score'] = fmt_score(p['score'] + pts)
            p['history'].append({"bid": p['bid'], "tricks": p['tricks'], "score": p['score']})

        self.round_idx += 1
        self.dealer_idx = (self.dealer_idx + 1) % 4
        self.start_round()

    async def broadcast_event(self, payload):
        txt = json.dumps(payload)
        for ws in list(self.connections.values()):
            try:
                await ws.send_text(txt)
            except Exception:
                pass

    async def broadcast(self):
        rnd = self.schedule[self.round_idx] if self.round_idx < len(self.schedule) else None
        assets = get_custom_assets()
        for pid, ws in list(self.connections.items()):
            me = next((p for p in self.players if p['id'] == pid), None)
            if not me:
                continue
            hide = (rnd and rnd['type'] == 'dark' and self.state == 'BIDDING')
            hand = [{
                "suit": c['suit'], "rank": c['rank'],
                "playable": (self.state == 'PLAYING' and self.players[self.turn_idx]['id'] == pid and self.valid_move(me['hand'], c))
            } for c in me['hand']]
            data = {
                "type": "state", "state": self.state, "round_idx": self.round_idx, "schedule": [r['label'] for r in self.schedule],
                "round_type": rnd['type'] if rnd else 'finished', "max_cards": rnd['cards'] if rnd else 0,
                "turn_id": self.players[self.turn_idx]['id'] if self.players else None,
                "my_id": pid, "hide_cards": hide, "my_hand": hand, "assets": assets, "table": self.table,
                "players": [{
                    "id": p['id'], "name": p['name'], "avatar": p['avatar'], "neon": p['neon'],
                    "wins": p['wins'], "games": p['games'],
                    "bid": p['bid'], "tricks": p['tricks'], "score": p['score'], "history": p['history']
                } for p in self.players]
            }
            try:
                await ws.send_text(json.dumps(data))
            except Exception:
                pass

    async def run_bots(self):
        while self.state in ("BIDDING", "PLAYING") and self.players[self.turn_idx]['is_bot']:
            await asyncio.sleep(0.5)
            bot = self.players[self.turn_idx]
            if self.state == "BIDDING":
                rnd = self.schedule[self.round_idx]
                if rnd['type'] == 'dark':
                    g = random.choice((0, 3))
                else:
                    mc = rnd['cards']
                    g = min(mc, sum(1 for c in bot['hand'] if c['suit'] == TRUMP or self.is_joker(c) or c['power'] >= 6))
                self.make_bid(bot['id'], g)
            elif self.state == "PLAYING":
                valid = [c for c in bot['hand'] if self.valid_move(bot['hand'], c)]
                c = random.choice(valid)
                self.play_card(bot['id'], c['suit'], c['rank'])
                if random.random() < 0.2:
                    await self.broadcast_event({"type": "sticker", "pid": bot['id'], "emoji": random.choice(["😂", "😡", "🤡", "👏", "🔥", "😎"])})
            if len(self.table) == 4:
                self.state = "RESOLVING"
                await self.broadcast()
                await asyncio.sleep(1.0)
                self.resolve_trick()
            await self.broadcast()

rooms = {}

@app.get("/")
async def index():
    with open(os.path.join(BASE_DIR, "index.html"), "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())

@app.get("/manifest.json")
async def manifest():
    assets = get_custom_assets()
    icons = [{"src": "/static/icon.png", "sizes": "512x512", "type": "image/png"}] if assets["has_icon"] else []
    return JSONResponse({
        "name": "Покер", "short_name": "Покер", "start_url": "/",
        "display": "standalone", "background_color": "#07140b", "theme_color": "#07140b",
        "icons": icons
    })

@app.websocket("/ws/{room_id}/{pid}/{name}")
async def ws_endpoint(ws: WebSocket, room_id: str, pid: str, name: str):
    await ws.accept()
    if room_id not in rooms:
        rooms[room_id] = Room(FULL_SCHEDULE)
    room = rooms[room_id]
    if not any(p['id'] == pid for p in room.players):
        room.add_player(pid, name, ws=ws)
        if len(room.players) == 4 and room.state == "WAITING":
            room.start_round()
    else:
        room.connections[pid] = ws
    await room.broadcast()
    asyncio.create_task(room.run_bots())
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            act = msg.get('action')
            if act == 'profile':
                me = next((p for p in room.players if p['id'] == pid), None)
                if me:
                    me['avatar'] = msg.get('avatar', '')
                    me['neon'] = msg.get('neon', 'gold')
                    me['wins'] = int(msg.get('wins', 0))
                    me['games'] = int(msg.get('games', 0))
                    await room.broadcast()
            elif act == 'sticker':
                await room.broadcast_event({"type": "sticker", "pid": pid, "emoji": msg.get('emoji', '👍')})
            elif act == 'fill_bots' and room.state == "WAITING":
                room.fill_bots()
                await room.broadcast()
                asyncio.create_task(room.run_bots())
            elif act == 'restart' and room.state == "FINISHED":
                room.round_idx = 0
                room.dealer_idx = 0
                for p in room.players:
                    p['score'] = 0
                    p['history'] = []
                room.start_round()
                await room.broadcast()
                asyncio.create_task(room.run_bots())
            elif act == 'bid' and room.make_bid(pid, int(msg['amount'])):
                await room.broadcast()
                asyncio.create_task(room.run_bots())
            elif act == 'play' and room.play_card(pid, msg['suit'], msg['rank']):
                if len(room.table) == 4:
                    room.state = "RESOLVING"
                    await room.broadcast()
                    await asyncio.sleep(1.0)
                    room.resolve_trick()
                await room.broadcast()
                asyncio.create_task(room.run_bots())
    except WebSocketDisconnect:
        room.connections.pop(pid, None)
        if room.state == "WAITING":
            room.players = [p for p in room.players if p['id'] != pid]
            if not room.players:
                rooms.pop(room_id, None)
            else:
                await room.broadcast()

if __name__ == "__main__":
    uvicorn.run("server:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))

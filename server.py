import random, asyncio, json, os
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

app = FastAPI()
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.makedirs(os.path.join(BASE_DIR, "static", "cards"), exist_ok=True)
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")

SUITS, RANKS, TRUMP = ['♠', '♥', '♦', '♣'], ['6', '7', '8', '9', '10', 'J', 'Q', 'K', 'A'], '♥'
FULL_SCHEDULE = (
    [{'cards': 1, 'type': 'normal', 'label': '1'}] * 4 +
    [{'cards': c, 'type': 'normal', 'label': str(c)} for c in range(2, 9)] +
    [{'cards': 9, 'type': 'normal', 'label': '9'}] * 4 +
    [{'cards': 9, 'type': 'dark', 'label': '9 Тёмн.'}] * 4 +
    [{'cards': 9, 'type': 'gold', 'label': '9 Золот.'}] * 4
)

def fmt_score(v):
    v = round(float(v), 2)
    return int(v) if v.is_integer() else v

class Room:
    def __init__(self, sched):
        self.schedule, self.players, self.connections, self.table = sched, [], {}, []
        self.round_idx = self.dealer_idx = self.turn_idx = 0
        self.state = "WAITING"

    def is_joker(self, c):
        return c['suit'] == '♠' and c['rank'] == '7'

    def add_player(self, pid, name, ws=None, is_bot=False, avatar="", neon="gold"):
        if len(self.players) < 4:
            self.players.append({"id": pid, "name": name, "is_bot": is_bot, "online": True, "mic": False, "avatar": avatar, "neon": neon, "hand": [], "bid": None, "tricks": 0, "score": 0, "streak": 0, "history": []})
            if ws:
                self.connections[pid] = ws

    def fill_bots(self):
        bots = [("Астра (Бот)", "cyan"), ("Вектор (Бот)", "pink"), ("Нова (Бот)", "green")]
        while len(self.players) < 4 and bots:
            n, ne = bots.pop(0)
            self.add_player(f"bot_{random.randint(100,999)}", n, is_bot=True, neon=ne)
        if len(self.players) == 4 and self.state == "WAITING":
            self.start_round()

    def replace_offline(self):
        for p in self.players:
            if not p['is_bot'] and not p['online']:
                p['is_bot'], p['name'] = True, p['name'] + " (Бот)"

    def start_round(self):
        if self.round_idx >= len(self.schedule):
            self.state = "FINISHED"
            return
        rnd = self.schedule[self.round_idx]
        deck = [{"suit": s, "rank": r, "power": i} for s in SUITS for i, r in enumerate(RANKS)]
        random.shuffle(deck)
        for p in self.players:
            p['hand'] = sorted([deck.pop() for _ in range(rnd['cards'])], key=lambda c: (SUITS.index(c['suit']), c['power']))
            p['bid'], p['tricks'] = None, 0
        self.table, self.turn_idx = [], (self.dealer_idx + 1) % 4
        self.state = "PLAYING" if rnd['type'] == 'gold' else "BIDDING"

    def valid_move(self, hand, card):
        if not self.table or self.is_joker(card):
            return True
        fc = next(iter(self.table))['card']
        if self.is_joker(fc):
            return card['suit'] == TRUMP if any(c['suit'] == TRUMP for c in hand) else True
        lead = fc['suit']
        if any(c['suit'] == lead and not self.is_joker(c) for c in hand):
            return card['suit'] == lead and not self.is_joker(card)
        if any(c['suit'] == TRUMP for c in hand):
            return card['suit'] == TRUMP
        return True

    def make_bid(self, pid, amt):
        if self.state != "BIDDING" or self.players[self.turn_idx]['id'] != pid:
            return False
        rnd = self.schedule[self.round_idx]
        if rnd['cards'] == 1:
            if amt not in (0, 3):
                return False
        elif not (0 <= amt <= rnd['cards']):
            return False
        self.players[self.turn_idx]['bid'] = amt
        self.turn_idx = (self.turn_idx + 1) % 4
        if all(p['bid'] is not None for p in self.players):
            self.state, self.turn_idx = "PLAYING", (self.dealer_idx + 1) % 4
        return True
    def play_card(self, pid, suit, rank):
        if self.state != "PLAYING" or self.players[self.turn_idx]['id'] != pid:
            return None
        p = self.players[self.turn_idx]
        card = next((c for c in p['hand'] if c['suit'] == suit and c['rank'] == rank), None)
        if not card or not self.valid_move(p['hand'], card):
            return None
        p['hand'].remove(card)
        self.table.append({"pid": pid, "card": card})
        self.turn_idx = (self.turn_idx + 1) % 4
        return card

    def resolve_trick(self):
        win = next(iter(self.table))
        for it in self.table[1:]:
            c, w = it['card'], win['card']
            if self.is_joker(c) or (not self.is_joker(w) and ((c['suit'] == TRUMP and w['suit'] != TRUMP) or (c['suit'] == w['suit'] and c['power'] > w['power']))):
                win = it
        wi = next(i for i, p in enumerate(self.players) if p['id'] == win['pid'])
        self.players[wi]['tricks'] += 1
        self.table, self.turn_idx = [], wi
        if not next(iter(self.players))['hand']:
            self.finish_round()
        else:
            self.state = "PLAYING"

    def finish_round(self):
        rnd = self.schedule[self.round_idx]
        rt = rnd['type']
        for p in self.players:
            if rt == 'gold':
                pts = p['tricks'] * 2
            elif rnd['cards'] == 1 and p['bid'] == 3:
                pts = 3 if p['tricks'] == 1 else -3
                p['streak'] = (p['streak'] + 1) if p['tricks'] == 1 else 0
            elif p['bid'] == 0:
                pts = 0.5 if p['tricks'] == 0 else p['tricks'] * 0.1
                p['streak'] = (p['streak'] + 1) if p['tricks'] == 0 else 0
            elif p['tricks'] == p['bid']:
                pts = p['bid']
                p['streak'] += 1
            else:
                pts = (p['tricks'] * 0.1) if p['tricks'] > p['bid'] else -(p['bid'] - p['tricks'])
                p['streak'] = 0
            p['score'] = fmt_score(p['score'] + pts)
            p['history'].append({"bid": p['bid'], "tricks": p['tricks'], "score": p['score']})
        self.round_idx += 1
        self.dealer_idx = (self.dealer_idx + 1) % 4
        self.start_round()

    async def broadcast_event(self, payload, skip_pid=None):
        txt = json.dumps(payload)
        for pid, ws in list(self.connections.items()):
            if pid == skip_pid:
                continue
            try:
                await ws.send_text(txt)
            except Exception:
                pass

    async def send_to(self, target_pid, payload):
        ws = self.connections.get(target_pid)
        if ws:
            try:
                await ws.send_text(json.dumps(payload))
            except Exception:
                pass

    async def broadcast(self):
        rnd = self.schedule[self.round_idx] if self.round_idx < len(self.schedule) else None
        has_off = any(not p['is_bot'] and not p['online'] for p in self.players)
        did = self.players[self.dealer_idx]['id'] if len(self.players) == 4 else None
        for pid, ws in list(self.connections.items()):
            me = next((p for p in self.players if p['id'] == pid), None)
            if not me:
                continue
            hide = (rnd and rnd['type'] == 'dark' and self.state == 'BIDDING')
            hand = [{"suit": c['suit'], "rank": c['rank'], "playable": (self.state == 'PLAYING' and self.players[self.turn_idx]['id'] == pid and self.valid_move(me['hand'], c))} for c in me['hand']]
            data = {"type": "state", "state": self.state, "round_idx": self.round_idx, "schedule": [r['label'] for r in self.schedule], "round_type": rnd['type'] if rnd else 'finished', "max_cards": rnd['cards'] if rnd else 0, "turn_id": self.players[self.turn_idx]['id'] if self.players else None, "dealer_id": did, "my_id": pid, "hide_cards": hide, "my_hand": hand, "table": self.table, "has_offline": has_off, "players": [{"id": p['id'], "name": p['name'], "online": p['online'], "mic": p.get('mic', False), "avatar": p['avatar'], "neon": p['neon'], "bid": p['bid'], "tricks": p['tricks'], "score": p['score'], "streak": p['streak'], "history": p['history']} for p in self.players]}
            try:
                await ws.send_text(json.dumps(data))
            except Exception:
                pass

    async def run_bots(self):
        while self.state in ("BIDDING", "PLAYING") and self.players[self.turn_idx]['is_bot']:
            await asyncio.sleep(0.55)
            bot = self.players[self.turn_idx]
            if self.state == "BIDDING":
                rnd = self.schedule[self.round_idx]
                g = random.choice((0, 3)) if rnd['cards'] == 1 else (random.randint(0, 4) if rnd['type'] == 'dark' else min(rnd['cards'], sum(1 for c in bot['hand'] if c['suit'] == TRUMP or self.is_joker(c) or c['power'] >= 6)))
                self.make_bid(bot['id'], g)
            elif self.state == "PLAYING":
                c = random.choice([x for x in bot['hand'] if self.valid_move(bot['hand'], x)])
                played = self.play_card(bot['id'], c['suit'], c['rank'])
                if played and self.is_joker(played):
                    await self.broadcast_event({"type": "joker_slam"})
                elif random.random() < 0.22:
                    await self.broadcast_event({"type": "chat", "pid": bot['id'], "name": bot['name'], "text": random.choice(["😎", "🤬", "👑", "🤣", "🤡"])})
            if len(self.table) == 4:
                self.state = "RESOLVING"
                await self.broadcast()
                await asyncio.sleep(1.0)
                self.resolve_trick()
            await self.broadcast()
rooms, lobby_users = {}, {}

async def broadcast_lobby():
    users = [{"id": k, "name": v["name"], "room": v["room"], "avatar": v["avatar"]} for k, v in lobby_users.items()]
    txt = json.dumps({"type": "lobby_list", "users": users})
    for v in list(lobby_users.values()):
        try:
            await v["ws"].send_text(txt)
        except Exception:
            pass

@app.get("/")
async def index():
    with open(os.path.join(BASE_DIR, "index.html"), "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())

@app.websocket("/lobby/{pid}")
async def lobby_endpoint(ws: WebSocket, pid: str):
    await ws.accept()
    lobby_users[pid] = {"ws": ws, "name": "Гость", "room": "", "avatar": ""}
    await broadcast_lobby()
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            act = msg.get("action")
            if act == "status":
                lobby_users[pid]["name"] = msg.get("name") or "Гость"
                lobby_users[pid]["room"] = msg.get("room", "")
                lobby_users[pid]["avatar"] = msg.get("avatar", "")
                await broadcast_lobby()
            elif act == "invite":
                target = lobby_users.get(msg.get("to"))
                if target:
                    await target["ws"].send_text(json.dumps({"type": "invite", "from_name": lobby_users[pid]["name"], "room": msg.get("room")}))
    except WebSocketDisconnect:
        lobby_users.pop(pid, None)
        await broadcast_lobby()

@app.websocket("/ws/{room_id}/{pid}/{name}")
async def ws_endpoint(ws: WebSocket, room_id: str, pid: str, name: str):
    await ws.accept()
    if room_id in rooms and rooms[room_id].state == "FINISHED" and not rooms[room_id].connections:
        rooms.pop(room_id, None)
    if room_id not in rooms:
        rooms[room_id] = Room(FULL_SCHEDULE)
    room = rooms[room_id]
    ex = next((p for p in room.players if p['id'] == pid), None)
    if ex:
        ex['online'], ex['name'], room.connections[pid] = True, name, ws
    elif len(room.players) < 4 and room.state == "WAITING":
        room.add_player(pid, name, ws=ws)
        if len(room.players) == 4:
            room.start_round()
    else:
        await ws.send_text(json.dumps({"type": "error", "msg": "Стол №" + room_id + " занят! Введите другой номер."}))
        await ws.close()
        return
    await room.broadcast()
    await room.broadcast_event({"type": "rtc_join", "pid": pid}, skip_pid=pid)
    asyncio.create_task(room.run_bots())
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            act = msg.get('action')
            if act == 'profile':
                me = next((p for p in room.players if p['id'] == pid), None)
                if me:
                    me['avatar'], me['neon'] = msg.get('avatar', ''), msg.get('neon', 'gold')
                    await room.broadcast()
            elif act == 'mic':
                me = next((p for p in room.players if p['id'] == pid), None)
                if me:
                    me['mic'] = bool(msg.get('on'))
                    await room.broadcast()
            elif act == 'rtc':
                await room.send_to(msg.get('to'), {"type": "rtc", "from": pid, "signal": msg.get('signal')})
            elif act == 'chat':
                await room.broadcast_event({"type": "chat", "pid": pid, "name": name, "text": str(msg.get('text', ''))[:60]})
            elif act == 'fill_bots' and room.state == "WAITING":
                room.fill_bots()
                await room.broadcast()
                asyncio.create_task(room.run_bots())
            elif act == 'replace_offline':
                room.replace_offline()
                await room.broadcast()
                asyncio.create_task(room.run_bots())
            elif act == 'restart' and room.state == "FINISHED":
                room.round_idx = room.dealer_idx = 0
                for p in room.players:
                    p['score'], p['streak'], p['history'] = 0, 0, []
                room.start_round()
                await room.broadcast()
                asyncio.create_task(room.run_bots())
            elif act == 'bid' and room.make_bid(pid, int(msg['amount'])):
                await room.broadcast()
                asyncio.create_task(room.run_bots())
            elif act == 'play':
                played = room.play_card(pid, msg['suit'], msg['rank'])
                if played:
                    if room.is_joker(played):
                        await room.broadcast_event({"type": "joker_slam"})
                    if len(room.table) == 4:
                        room.state = "RESOLVING"
                        await room.broadcast()
                        await asyncio.sleep(1.0)
                        room.resolve_trick()
                    await room.broadcast()
                    asyncio.create_task(room.run_bots())
    except WebSocketDisconnect:
        room.connections.pop(pid, None)
        p = next((x for x in room.players if x['id'] == pid), None)
        if p:
            p['online'], p['mic'] = False, False
        if not room.connections:
            rooms.pop(room_id, None)
        else:
            if room.state == "WAITING":
                room.players = [x for x in room.players if x['id'] != pid]
            await room.broadcast()

if __name__ == "__main__":
    uvicorn.run("server:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))

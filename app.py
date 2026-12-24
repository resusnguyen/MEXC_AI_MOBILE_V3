# -*- coding: utf-8 -*-
"""
MEXC AI MOBILE V3 - MULTI-EXCHANGE PAPER TRADING
Public market data only. No API keys. Never sends real orders.
"""
import io, json, math, sqlite3, time
from datetime import datetime, timezone
from pathlib import Path

import ccxt
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

APP_DIR = Path(__file__).resolve().parent
DB_PATH = APP_DIR / "v3_demo.sqlite"
START_CAPITAL = 1000.0
MAX_POSITIONS = 5
RISK_PCT = 0.01
MIN_RR = 2.0
SCAN_SECONDS = 60
MAX_SCAN_TOTAL = 50
EXCHANGE_IDS = ["mexc", "binanceusdm", "bybit", "okx", "bitget", "gateio", "bingx"]
EXCHANGE_NAMES = {
    "mexc":"MEXC", "binanceusdm":"Binance", "bybit":"Bybit",
    "okx":"OKX", "bitget":"Bitget", "gateio":"Gate.io", "bingx":"BingX"
}
TF_MAP = {"M5":"5m", "M15":"15m", "M30":"30m", "H1":"1h", "H4":"4h", "D1":"1d"}

st.set_page_config(page_title="MEXC AI MOBILE V3", page_icon="📈", layout="wide")
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');
html, body, [class*="css"] {font-family:Inter,sans-serif;}
.stApp {background:radial-gradient(circle at 10% 0%,#142b4a 0%,#081321 42%,#050a12 100%);color:#eaf2ff;}
.block-container {padding-top:1rem;padding-bottom:2rem;max-width:1500px;}
[data-testid="stSidebar"] {background:linear-gradient(180deg,#101e34,#08111e);}
div[data-testid="stMetric"] {background:linear-gradient(145deg,#142944,#0d1a2c);border:1px solid #294563;padding:12px;border-radius:14px;}
div[data-testid="stMetric"] label {color:#9db4d0!important;}
div[data-testid="stMetric"] [data-testid="stMetricValue"] {color:#f3f7ff!important;}
div.stButton>button {border-radius:11px;font-weight:700;border:1px solid #315578;}
.coin-row {background:#10223a;border:1px solid #203d5d;border-radius:12px;padding:10px;margin:4px 0;}
.good {color:#23d7a0;font-weight:800}.bad {color:#ff657c;font-weight:800}
.small {font-size:12px;color:#94abc7}
div[data-testid="stDataFrame"] {border:1px solid #294563;border-radius:12px;overflow:hidden;}
</style>
""", unsafe_allow_html=True)

# ---------------- DATABASE ----------------
def db():
    con = sqlite3.connect(DB_PATH, timeout=20, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        con.execute("""CREATE TABLE IF NOT EXISTS positions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, exchange TEXT, symbol TEXT, side TEXT,
            entry REAL, qty REAL, sl REAL, tp REAL, opened TEXT, status TEXT,
            last_price REAL, entry_fee REAL DEFAULT 0, initial_risk REAL)""")
        con.execute("""CREATE TABLE IF NOT EXISTS trades(
            id INTEGER PRIMARY KEY AUTOINCREMENT, exchange TEXT, symbol TEXT, side TEXT,
            entry REAL, exit REAL, qty REAL, opened TEXT, closed TEXT, pnl REAL, reason TEXT)""")
        con.execute("CREATE TABLE IF NOT EXISTS signals(ts TEXT, exchange TEXT, symbol TEXT, side TEXT, score INTEGER, price REAL, reason TEXT)")
        if con.execute("SELECT 1 FROM meta WHERE k='balance'").fetchone() is None:
            con.execute("INSERT INTO meta(k,v) VALUES('balance',?)",(str(START_CAPITAL),))
        if con.execute("SELECT 1 FROM meta WHERE k='capital'").fetchone() is None:
            con.execute("INSERT INTO meta(k,v) VALUES('capital',?)",(str(START_CAPITAL),))
        if con.execute("SELECT 1 FROM meta WHERE k='last_scan'").fetchone() is None:
            con.execute("INSERT INTO meta(k,v) VALUES('last_scan','0')")
        if con.execute("SELECT 1 FROM meta WHERE k='last_scan_count'").fetchone() is None:
            con.execute("INSERT INTO meta(k,v) VALUES('last_scan_count','0')")

def get_meta(k, default=""):
    with db() as con:
        r=con.execute("SELECT v FROM meta WHERE k=?",(k,)).fetchone()
        return r["v"] if r else default

def set_meta(k,v):
    with db() as con:
        con.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",(k,str(v)))

def get_positions():
    with db() as con: return [dict(x) for x in con.execute("SELECT * FROM positions WHERE status='OPEN' ORDER BY id DESC")]

def get_history():
    with db() as con: return [dict(x) for x in con.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 200")]

init_db()

# ---------------- EXCHANGES ----------------
@st.cache_resource(show_spinner=False)
def make_exchange(exchange_id):
    cls = getattr(ccxt, exchange_id)
    opts = {"enableRateLimit": True, "timeout": 15000}
    if exchange_id == "binanceusdm":
        ex = cls(opts)
    else:
        opts["options"] = {"defaultType":"swap"}
        ex = cls(opts)
    return ex

def is_usdt_swap(m):
    return bool(m.get("swap") and m.get("quote")=="USDT" and m.get("active",True))

def safe_float(x, default=0.0):
    try:
        v=float(x)
        return v if math.isfinite(v) else default
    except Exception: return default

def fetch_universe(exchange_id, limit):
    ex=make_exchange(exchange_id)
    markets=ex.load_markets()
    tickers=ex.fetch_tickers()
    rows=[]
    for sym,t in tickers.items():
        m=markets.get(sym)
        if not m or not is_usdt_swap(m): continue
        qv=safe_float(t.get("quoteVolume"))
        last=safe_float(t.get("last"))
        if last<=0: continue
        rows.append({"exchange":exchange_id,"symbol":sym,"last":last,"quoteVolume":qv,
                     "change":safe_float(t.get("percentage"))})
    rows.sort(key=lambda x:x["quoteVolume"],reverse=True)
    return rows[:limit]

# ---------------- INDICATORS / STRATEGY ----------------
def indicators(raw):
    d=raw.copy()
    for n in (20,50,100,200):
        d[f"EMA{n}"]=d["close"].ewm(span=n,adjust=False).mean()
    delta=d["close"].diff()
    gain=delta.clip(lower=0)
    loss=-delta.clip(upper=0)
    avg_gain=gain.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    avg_loss=loss.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    rs=avg_gain/avg_loss.replace(0,np.nan)
    d["RSI14"]=100-(100/(1+rs))
    d["RSI14"]=d["RSI14"].fillna(50)
    d["RSI_EMA9"]=d["RSI14"].ewm(span=9,adjust=False).mean()
    tr=pd.concat([(d["high"]-d["low"]), (d["high"]-d["close"].shift()).abs(),
                  (d["low"]-d["close"].shift()).abs()],axis=1).max(axis=1)
    d["ATR14"]=tr.rolling(14).mean()
    return d

def h1_signal(d):
    # Closed candles only; identify a recent local RSI pivot and turn.
    if len(d)<220: return None
    x=d.iloc[-2]
    p=d.iloc[-3]
    rsi=d["RSI14"]
    # Recent 5 closed values excluding latest; local trough/peak within a small window.
    recent=rsi.iloc[-7:-2].to_numpy()
    ema_up=x["RSI_EMA9"]>p["RSI_EMA9"]
    ema_down=x["RSI_EMA9"]<p["RSI_EMA9"]
    rsi_up=x["RSI14"]>p["RSI14"]
    rsi_down=x["RSI14"]<p["RSI14"]
    trough=(len(recent)>=4 and recent[-2] <= np.min(recent[:-1]) and rsi_up)
    peak=(len(recent)>=4 and recent[-2] >= np.max(recent[:-1]) and rsi_down)
    long_trend=x["EMA20"]>x["EMA50"]>x["EMA100"]>x["EMA200"]
    short_trend=x["EMA20"]<x["EMA50"]<x["EMA100"]<x["EMA200"]
    if long_trend and trough and ema_up and rsi_up:
        return "LONG", x, "H1: EMA xếp tăng; RSI14 tạo đáy quay lên; EMA9 RSI hướng lên"
    if short_trend and peak and ema_down and rsi_down:
        return "SHORT", x, "H1: EMA xếp giảm; RSI14 tạo đỉnh quay xuống; EMA9 RSI hướng xuống"
    return None

def lower_tf_confirm(ex, symbol, side):
    # M15/M5 are entry timing aids; neither can reverse H1.
    try:
        a=ex.fetch_ohlcv(symbol,"15m",limit=60)
        b=ex.fetch_ohlcv(symbol,"5m",limit=60)
        if len(a)<25 or len(b)<25: return False
        m15=pd.DataFrame(a,columns=["ts","open","high","low","close","volume"])
        m5=pd.DataFrame(b,columns=["ts","open","high","low","close","volume"])
        # Last completed candle direction; lightweight pullback/turn confirmation.
        c15=m15.iloc[-2]; p15=m15.iloc[-3]
        c5=m5.iloc[-2]; p5=m5.iloc[-3]
        if side=="LONG":
            return (c15["close"]>=p15["close"] or c15["close"]>c15["open"]) and c5["close"]>c5["open"]
        return (c15["close"]<=p15["close"] or c15["close"]<c15["open"]) and c5["close"]<c5["open"]
    except Exception: return False

def size_trade(balance, entry, sl, side):
    risk=balance*RISK_PCT
    distance=abs(entry-sl)
    if distance<=0: return 0,0
    qty=risk/distance
    return qty,risk

def log_signal(exchange_id,symbol,side,score,price,reason):
    with db() as con:
        con.execute("INSERT INTO signals VALUES(?,?,?,?,?,?,?)",
          (datetime.now(timezone.utc).isoformat(),exchange_id,symbol,side,int(score),float(price),reason))

def maybe_open_demo(exchange_id,symbol,side,entry,atr,reason):
    positions=get_positions()
    if len(positions)>=MAX_POSITIONS: return
    if any(p["exchange"]==exchange_id and p["symbol"]==symbol for p in positions): return
    balance=safe_float(get_meta("balance"),START_CAPITAL)
    if side=="LONG":
        sl=entry-max(1.5*atr,entry*0.002)
        tp=entry+(entry-sl)*MIN_RR
    else:
        sl=entry+max(1.5*atr,entry*0.002)
        tp=entry-(sl-entry)*MIN_RR
    qty,risk=size_trade(balance,entry,sl,side)
    if qty<=0 or not math.isfinite(qty): return
    # Notional cap keeps simulated margin conservative.
    qty=min(qty,(balance*3)/entry)
    with db() as con:
        con.execute("""INSERT INTO positions(exchange,symbol,side,entry,qty,sl,tp,opened,status,last_price,entry_fee,initial_risk)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (exchange_id,symbol,side,entry,qty,sl,tp,datetime.now(timezone.utc).isoformat(),"OPEN",entry,0,risk))

def update_open_positions():
    positions=get_positions()
    for p in positions:
        try:
            ex=make_exchange(p["exchange"])
            t=ex.fetch_ticker(p["symbol"])
            price=safe_float(t.get("last"),p["last_price"])
            if price<=0: continue
            pnl=(price-p["entry"])*p["qty"] if p["side"]=="LONG" else (p["entry"]-price)*p["qty"]
            reason=None
            if p["side"]=="LONG" and price<=p["sl"]: reason="Stop Loss"
            elif p["side"]=="SHORT" and price>=p["sl"]: reason="Stop Loss"
            elif p["side"]=="LONG" and price>=p["tp"]: reason="Take Profit"
            elif p["side"]=="SHORT" and price<=p["tp"]: reason="Take Profit"
            with db() as con:
                con.execute("UPDATE positions SET last_price=? WHERE id=?",(price,p["id"]))
                if reason:
                    con.execute("""INSERT INTO trades(exchange,symbol,side,entry,exit,qty,opened,closed,pnl,reason)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (p["exchange"],p["symbol"],p["side"],p["entry"],price,p["qty"],p["opened"],
                     datetime.now(timezone.utc).isoformat(),pnl,reason))
                    bal=safe_float(get_meta("balance"),START_CAPITAL)+pnl
                    con.execute("UPDATE meta SET v=? WHERE k='balance'",(str(bal),))
                    con.execute("UPDATE positions SET status='CLOSED' WHERE id=?",(p["id"],))
        except Exception: continue

def close_demo_position(pos_id, fraction=1.0):
    with db() as con:
        p=con.execute("SELECT * FROM positions WHERE id=? AND status='OPEN'",(pos_id,)).fetchone()
        if not p: return
        try:
            price=safe_float(make_exchange(p["exchange"]).fetch_ticker(p["symbol"]).get("last"),p["last_price"])
        except Exception: price=p["last_price"]
        qty=p["qty"]*fraction
        pnl=(price-p["entry"])*qty if p["side"]=="LONG" else (p["entry"]-price)*qty
        bal=safe_float(get_meta("balance"),START_CAPITAL)+pnl
        con.execute("UPDATE meta SET v=? WHERE k='balance'",(str(bal),))
        if fraction>=0.999:
            con.execute("UPDATE positions SET status='CLOSED',last_price=? WHERE id=?",(price,pos_id))
        else:
            con.execute("UPDATE positions SET qty=qty-?,last_price=? WHERE id=?",(qty,price,pos_id))
        con.execute("""INSERT INTO trades(exchange,symbol,side,entry,exit,qty,opened,closed,pnl,reason)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (p["exchange"],p["symbol"],p["side"],p["entry"],price,qty,p["opened"],
         datetime.now(timezone.utc).isoformat(),pnl,"Đóng thủ công"))

# ---------------- SCAN ----------------
def do_scan(exchange_ids, auto_trade, scan_limit):
    all_rows=[]; errors=[]
    per=max(1,math.ceil(scan_limit/max(1,len(exchange_ids))))
    for exid in exchange_ids:
        try:
            all_rows.extend(fetch_universe(exid,per))
        except Exception as e:
            errors.append(f"{EXCHANGE_NAMES.get(exid,exid)}: {str(e)[:100]}")
    all_rows.sort(key=lambda x:x["quoteVolume"],reverse=True)
    all_rows=all_rows[:scan_limit]
    out=[]
    for row in all_rows:
        exid=row["exchange"]; sym=row["symbol"]
        try:
            ex=make_exchange(exid)
            raw=ex.fetch_ohlcv(sym,"1h",limit=240)
            if len(raw)<220: continue
            d=pd.DataFrame(raw,columns=["ts","open","high","low","close","volume"])
            d=indicators(d)
            sig=h1_signal(d)
            side=sig[0] if sig else "WAIT"
            score=85 if sig else 0
            reason=sig[2] if sig else "H1 chưa đủ điều kiện đồng thời"
            if sig:
                confirmed=lower_tf_confirm(ex,sym,side)
                if not confirmed:
                    side="WAIT"
                    reason += "; M15/M5 chưa xác nhận điểm vào"
                else:
                    score=88
                    if auto_trade:
                        atr=safe_float(d.iloc[-2]["ATR14"])
                        if atr>0: maybe_open_demo(exid,sym,sig[0],safe_float(d.iloc[-2]["close"]),atr,reason)
                    log_signal(exid,sym,sig[0],score,safe_float(d.iloc[-2]["close"]),reason)
            out.append({**row,"side":side,"score":score,"reason":reason})
        except Exception as e:
            out.append({**row,"side":"ERROR","score":0,"reason":str(e)[:90]})
    set_meta("last_scan",time.time())
    set_meta("last_scan_count",len(out))
    return out,errors

# ---------------- UI ----------------
st.markdown("## ⚡ MEXC AI MOBILE V3")
st.caption("MULTI-EXCHANGE FUTURES · EMA + RSI · H1 SIGNAL · PAPER TRADING ONLY")
with st.sidebar:
    st.markdown("### ⚙️ Điều khiển")
    selected=st.multiselect("Sàn Futures USDT",EXCHANGE_IDS,default=["mexc","binanceusdm","bybit","okx","bitget"],
       format_func=lambda x:EXCHANGE_NAMES[x])
    scan_limit=st.slider("Số cặp quét mỗi vòng (tổng các sàn)",10,50,50,5)
    auto_scan=st.toggle("Tự động quét",value=True)
    auto_trade=st.toggle("Tự mở lệnh DEMO",value=False)
    st.caption("Tự quét 60 giây/lần khi ứng dụng đang hoạt động. Tự mở lệnh Demo mặc định tắt.")
    if st.button("🔎 Quét ngay",use_container_width=True):
        st.session_state.force_scan=True
    if st.button("↻ Cập nhật giá lệnh",use_container_width=True):
        update_open_positions()
        st.rerun()
    st.divider()
    st.metric("Chu kỳ quét", "60 giây")
    st.metric("Tối đa vị thế", f"{MAX_POSITIONS}")
    st.metric("Rủi ro mỗi lệnh", "1%")

# Update simulated positions on each app refresh so SL/TP and PnL are monitored.
update_open_positions()
capital=safe_float(get_meta("capital"),START_CAPITAL)
balance=safe_float(get_meta("balance"),START_CAPITAL)
positions=get_positions()
unrealized=0.0
for p in positions:
    price=safe_float(p["last_price"],p["entry"])
    try:
        price=safe_float(make_exchange(p["exchange"]).fetch_ticker(p["symbol"]).get("last"),price)
    except Exception: pass
    unrealized += (price-p["entry"])*p["qty"] if p["side"]=="LONG" else (p["entry"]-price)*p["qty"]
    with db() as con: con.execute("UPDATE positions SET last_price=? WHERE id=?",(price,p["id"]))
equity=balance+unrealized
margin=sum((p["entry"]*p["qty"])/3 for p in positions)
available=max(0,equity-margin)

st.markdown("### 💼 TÀI KHOẢN DEMO")
m1,m2,m3,m4=st.columns(4)
m1.metric("Vốn ban đầu",f"{capital:,.2f} USDT")
m2.metric("Balance",f"{balance:,.2f} USDT")
m3.metric("PnL chưa chốt",f"{unrealized:+,.2f} USDT",delta_color="normal")
m4.metric("Equity",f"{equity:,.2f} USDT",delta=f"{equity-capital:+,.2f} từ vốn đầu")
st.caption(f"Vốn khả dụng ước tính: {available:,.2f} USDT · Ký quỹ mô phỏng 3x · Balance chỉ đổi khi đóng lệnh; Equity thay đổi theo PnL chưa chốt.")

# Automatic scan scheduler; the browser tab must remain active.
last_scan=safe_float(get_meta("last_scan"),0)
should_scan=bool(st.session_state.get("force_scan",False)) or (auto_scan and time.time()-last_scan>=SCAN_SECONDS)
if should_scan and selected:
    st.session_state.force_scan=False
    with st.spinner("Đang quét dữ liệu Futures trên các sàn đã chọn..."):
        market_rows,scan_errors=do_scan(selected,auto_trade,scan_limit)
    st.session_state.market_rows=market_rows
    st.session_state.scan_errors=scan_errors
elif "market_rows" not in st.session_state:
    st.session_state.market_rows=[]
    st.session_state.scan_errors=[]

last_scan=safe_float(get_meta("last_scan"),0)
if last_scan:
    st.caption(f"Quét gần nhất: {datetime.fromtimestamp(last_scan).strftime('%H:%M:%S')} · Đã kiểm tra {get_meta('last_scan_count','0')} cặp · Mục tiêu 60 giây/lần")
if st.session_state.get("scan_errors"):
    with st.expander("Một số sàn không kết nối được"):
        for e in st.session_state.scan_errors: st.warning(e)

st.markdown("### 🔍 MARKET SCANNER")
rows=st.session_state.get("market_rows",[])
if rows:
    dfm=pd.DataFrame(rows)
    dfm["Sàn"]=dfm["exchange"].map(EXCHANGE_NAMES)
    # CoinCap icon CDN: symbols without a matching icon fall back to Streamlit's blank image cell.
    def coin_logo(sym):
        base=sym.split("/")[0].replace("1000","").replace("K","").lower()
        return f"https://assets.coincap.io/assets/icons/{base}@2x.png"
    dfm["Logo"]=dfm["symbol"].apply(coin_logo)
    dfm["Cặp"]=dfm["symbol"]
    dfm["Giá"]=dfm["last"]
    dfm["24h %"]=dfm["change"]
    dfm["Tín hiệu"]=dfm["side"].map({"LONG":"🟢 LONG","SHORT":"🔴 SHORT","WAIT":"⚪ CHỜ","ERROR":"⚠️ LỖI"}).fillna("CHỜ")
    dfm["Điểm"]=dfm["score"]
    st.dataframe(dfm[["Logo","Sàn","Cặp","Giá","24h %","Tín hiệu","Điểm","quoteVolume"]].rename(columns={"quoteVolume":"KL 24h USDT"}),
                 column_config={"Logo":st.column_config.ImageColumn("Coin",help="Logo coin từ CoinCap icon CDN",width="small")},
                 use_container_width=True,hide_index=True,height=420)
else:
    st.info("Chưa có dữ liệu. Chọn sàn rồi bấm Quét ngay hoặc bật Tự động quét.")

st.markdown("### 📂 LỆNH DEMO ĐANG MỞ")
positions=get_positions()
if positions:
    for p in positions:
        try:
            price=safe_float(make_exchange(p["exchange"]).fetch_ticker(p["symbol"]).get("last"),p["last_price"])
        except Exception: price=p["last_price"]
        pnl=(price-p["entry"])*p["qty"] if p["side"]=="LONG" else (p["entry"]-price)*p["qty"]
        title=f"{EXCHANGE_NAMES.get(p['exchange'],p['exchange'])} · {p['symbol']} · {p['side']}"
        with st.expander(f"{'🟢' if pnl>=0 else '🔴'} {title} | PnL {pnl:+.3f} USDT",expanded=False):
            a,b,c,d=st.columns(4)
            a.metric("Entry",f"{p['entry']:.8g}")
            b.metric("Giá hiện tại",f"{price:.8g}")
            c.metric("PnL",f"{pnl:+.3f} USDT")
            d.metric("SL / TP",f"{p['sl']:.8g} / {p['tp']:.8g}")
            st.caption(f"Mở lúc: {p['opened']} · Khối lượng mô phỏng: {p['qty']:.6g}")
            q1,q2=st.columns(2)
            if q1.button("Đóng 50%",key=f"half_{p['id']}"):
                close_demo_position(p["id"],0.5); st.rerun()
            if q2.button("Đóng 100%",key=f"full_{p['id']}"):
                close_demo_position(p["id"],1.0); st.rerun()
else:
    st.info("Chưa có lệnh Demo đang mở.")

st.markdown("### 📈 BIỂU ĐỒ NẾN")
symbols_for_chart=[(r["exchange"],r["symbol"]) for r in rows]
if symbols_for_chart:
    labels=[f"{EXCHANGE_NAMES.get(e,e)} · {s}" for e,s in symbols_for_chart]
    chosen=st.selectbox("Chọn coin",range(len(labels)),format_func=lambda i:labels[i])
    exid,symbol=symbols_for_chart[chosen]
    tf_label=st.selectbox("Khung thời gian",list(TF_MAP.keys()),index=3)
    try:
        candles=make_exchange(exid).fetch_ohlcv(symbol,TF_MAP[tf_label],limit=180)
        cd=pd.DataFrame(candles,columns=["ts","open","high","low","close","volume"])
        cd["time"]=pd.to_datetime(cd["ts"],unit="ms")
        cd=indicators(cd)
        fig=make_subplots(rows=2,cols=1,shared_xaxes=True,vertical_spacing=.04,row_heights=[0.72,.28])
        fig.add_trace(go.Candlestick(x=cd.time,open=cd.open,high=cd.high,low=cd.low,close=cd.close,name="Nến"),row=1,col=1)
        for n,col in [(20,"#20c997"),(50,"#4dabf7"),(100,"#b197fc"),(200,"#ffb454")]:
            fig.add_trace(go.Scatter(x=cd.time,y=cd[f"EMA{n}"],name=f"EMA{n}",line=dict(width=1,color=col)),row=1,col=1)
        fig.add_trace(go.Scatter(x=cd.time,y=cd.RSI14,name="RSI14",line=dict(color="#22d3ee",width=1.5)),row=2,col=1)
        fig.add_trace(go.Scatter(x=cd.time,y=cd.RSI_EMA9,name="EMA9 RSI",line=dict(color="#fbbf24",width=1.5)),row=2,col=1)
        # Mark historical paper entries on this symbol.
        with db() as con:
            marks=[dict(x) for x in con.execute("SELECT side,entry,opened FROM positions WHERE exchange=? AND symbol=? UNION ALL SELECT side,entry,opened FROM trades WHERE exchange=? AND symbol=?",
                    (exid,symbol,exid,symbol))]
        for mark in marks:
            try:
                mt=pd.to_datetime(mark["opened"],utc=True).tz_convert(None)
                fig.add_trace(go.Scatter(x=[mt],y=[mark["entry"]],mode="markers+text",
                    text=["B" if mark["side"]=="LONG" else "S"],textposition="top center",
                    marker=dict(size=13,color="#00d68f" if mark["side"]=="LONG" else "#ff5364",symbol="triangle-up"),
                    name="Điểm vào"),row=1,col=1)
            except Exception: pass
        fig.update_layout(template="plotly_dark",height=570,margin=dict(l=5,r=5,t=25,b=5),
            paper_bgcolor="#081321",plot_bgcolor="#081321",xaxis_rangeslider_visible=True,
            legend=dict(orientation="h",y=1.03),dragmode="pan")
        fig.update_yaxes(fixedrange=False)
        fig.update_xaxes(rangeslider_visible=True)
        st.plotly_chart(fig,use_container_width=True,config={"scrollZoom":True,"displaylogo":False,"responsive":True})
        st.caption("Có thể kéo để di chuyển và dùng thao tác zoom trên biểu đồ. Trên điện thoại dùng hai ngón tay để phóng to/thu nhỏ.")
    except Exception as e:
        st.warning(f"Không tải được biểu đồ: {str(e)[:160]}")
else:
    st.caption("Biểu đồ sẽ xuất hiện sau khi có kết quả quét.")

st.markdown("### 🧾 LỊCH SỬ GIAO DỊCH")
hist=get_history()
if hist:
    dh=pd.DataFrame(hist)
    dh["Sàn"]=dh["exchange"].map(EXCHANGE_NAMES)
    dh["Kết quả"]=dh["pnl"].apply(lambda x:"🟢 LỜI" if x>=0 else "🔴 LỖ")
    st.dataframe(dh[["closed","Sàn","symbol","side","entry","exit","qty","pnl","Kết quả","reason"]],
                 use_container_width=True,hide_index=True)
    csv=dh.to_csv(index=False).encode("utf-8-sig")
    st.download_button("⬇️ Tải lịch sử CSV",csv,"MEXC_AI_MOBILE_V3_history.csv","text/csv")
else:
    st.caption("Chưa có giao dịch đóng.")

st.markdown("---")
st.caption("V3 là phần mềm mô phỏng học tập. Dữ liệu công khai có thể bị giới hạn theo sàn/khu vực. Không có API key, không gửi lệnh thật. Streamlit Cloud miễn phí có thể ngủ; ứng dụng cần còn hoạt động để tự quét. SQLite trên hosting miễn phí có thể không bền vững sau khi khởi động lại.")
try:
    from streamlit_autorefresh import st_autorefresh
    if auto_scan: st_autorefresh(interval=5000,key="mobile_v3_refresh")
except Exception:
    st.warning("Thiếu streamlit-autorefresh; hãy cài thư viện theo requirements.txt để tự cập nhật.")

# Explicitly initialize empty session flags for the next rerun.
if "force_scan" not in st.session_state: st.session_state.force_scan=False

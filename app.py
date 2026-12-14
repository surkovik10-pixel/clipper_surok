import os, sys, re, json, time, uuid, socket, shutil, threading, webbrowser, subprocess
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from urllib.parse import urljoin, quote

BASE = os.path.dirname(os.path.abspath(__file__))
if sys.stdout is None:  # запуск через pythonw: консоли нет, пишем лог в файл
    sys.stdout = sys.stderr = open(os.path.join(BASE, "app.log"), "w", encoding="utf-8", buffering=1)
os.environ["PATH"] = os.path.join(BASE, "ffmpeg") + os.pathsep + os.environ["PATH"]  # ffmpeg, скачанный install.py

import requests, yt_dlp
from requests.adapters import HTTPAdapter
from flask import Flask, request, jsonify, Response, send_from_directory
from werkzeug.serving import WSGIRequestHandler
try:  # ffmpeg приезжает вместе с библиотеками (pip), отдельно его скачивать не нужно
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FFMPEG = "ffmpeg"  # запасной вариант: ffmpeg из PATH

WSGIRequestHandler.protocol_version = "HTTP/1.1"  # keep-alive: плеер грузит сегменты заметно быстрее
OUT = os.path.join(os.path.expanduser("~"), "Videos", "clipper_surok")  # сюда падают готовые клипы
PARTS, PAUSED = os.path.join(BASE, "parts"), os.path.join(BASE, "paused.json")
FRAGS, SETTINGS = os.path.join(BASE, "fragments"), os.path.join(BASE, "settings.json")
NOTES = os.path.join(BASE, "notes.json")
os.makedirs(OUT, exist_ok=True)
app = Flask(__name__, static_folder="static")
STREAMS, JOBS, PROCS, PROG, SEM, LOCK, LAST = {}, {}, {}, {}, threading.Semaphore(3), threading.Lock(), [time.time()]
ETA = {}  # для расчёта оставшегося времени
POOL = ThreadPoolExecutor(12)  # общий лимит параллельных загрузок сегментов на все вырезки сразу
from urllib3.util.retry import Retry
S = requests.Session()  # повторы при обрывах соединения и 5xx
_ad = HTTPAdapter(pool_connections=8, pool_maxsize=64, max_retries=Retry(total=4, backoff_factor=0.3, status_forcelist=(500, 502, 503, 504)))
S.mount("https://", _ad); S.mount("http://", _ad)
ACTIVE = ("queued", "download", "upload")


class Cancelled(Exception):
    pass


class Fatal(Exception):  # повторять бессмысленно
    pass


def save():  # незавершённые вырезки хранятся в paused.json и переживают закрытие программы
    keep = [{**j, "state": "paused", "status": "Пауза", "pct": 0, "stop": ""}
            for j in list(JOBS.values()) if j["state"] in ("queued", "download", "paused")]
    with LOCK, open(PAUSED, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False)


def load_paused():
    try:
        for j in json.load(open(PAUSED, encoding="utf-8")):
            JOBS[j["id"]] = j
    except (OSError, ValueError):
        pass


def load_stream(url):
    with yt_dlp.YoutubeDL({"quiet": True, "noplaylist": True, "retries": 5, "extractor_retries": 5, "socket_timeout": 20}) as y:
        d = y.extract_info(url, download=False)
    fs, sid = d.get("formats") or [d], uuid.uuid4().hex[:8]
    # для плеера берём лёгкое качество (<=480p): оно не тормозит. Вырезки качаются в максимальном.
    mux = [f for f in fs if f.get("url") and f.get("vcodec") != "none" and f.get("acodec") != "none"]
    small = [f for f in mux if (f.get("height") or 9999) <= 480]
    pre = max(small, key=lambda f: f.get("height") or 0) if small else \
        min(mux, key=lambda f: f.get("height") or 9999) if mux else (d.get("requested_formats") or [d])[0]
    hd = lambda f: f.get("http_headers") or d.get("http_headers") or {}
    STREAMS[sid] = {"page": url, "headers": {**hd(pre), "Accept-Encoding": "identity"},
                    "dl": [{"url": f["url"], "headers": hd(f), "hls": "m3u8" in (f.get("protocol") or "") or ".m3u8" in f["url"]} for f in (d.get("requested_formats") or [d])]}
    return sid, d, pre, fs


@app.get("/")
def index():
    return send_from_directory("static", "index.html")


@app.post("/api/info")
def info():
    try:
        sid, d, pre, fs = load_stream(request.json["url"].strip())
    except Exception as e:
        return jsonify(error=str(e)), 400
    sb, sbs = None, [f for f in fs if f.get("format_note") == "storyboard" and f.get("fragments") and f.get("columns")]
    if sbs and d.get("duration"):  # раскадровка для превью при наведении (есть у Twitch и YouTube)
        w = lambda f: f.get("width") or 0
        f = max([s for s in sbs if w(s) <= 360] or [], key=w, default=None) or min(sbs, key=w)
        n, per = len(f["fragments"]), f["rows"] * f["columns"]
        sb = {"w": f["width"], "h": f["height"], "cols": f["columns"], "rows": f["rows"], "n": n,
              "fps": f.get("fps") or per * n / d["duration"],
              "frags": [f"/proxy/{sid}?u=" + quote(x["url"], safe="") for x in f["fragments"]]}
    return jsonify(id=sid, title=d.get("title"), duration=d.get("duration"), sb=sb,
                   hls="m3u8" in (pre.get("protocol") or "") or ".m3u8" in pre["url"],
                   src=f"/proxy/{sid}?u=" + quote(pre["url"], safe=""))


@app.get("/proxy/<sid>")  # прокси убирает проблемы с CORS и отдаёт плееру m3u8/сегменты/mp4 с Range
def proxy(sid):
    u, h = request.args["u"], dict(STREAMS[sid]["headers"])
    if "Range" in request.headers:
        h["Range"] = request.headers["Range"]
    r = S.get(u, headers=h, stream=True, timeout=30)
    if ".m3u8" in u.split("?")[0] or "mpegurl" in r.headers.get("Content-Type", "").lower():
        wrap = lambda x: f"/proxy/{sid}?u=" + quote(urljoin(r.url, x), safe="")
        lines = [wrap(l) if l and not l.startswith("#") else re.sub(r'URI="([^"]+)"', lambda m: f'URI="{wrap(m.group(1))}"', l)
                 for l in r.text.splitlines()]
        return Response("\n".join(lines), content_type="application/vnd.apple.mpegurl")
    keep = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges")
    hdr = {k: v for k, v in r.headers.items() if k in keep}
    hdr["Cache-Control"] = "public, max-age=3600"
    return Response(r.iter_content(262144), status=r.status_code, headers=hdr)


CODEC = lambda precise: ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "192k"] if precise else ["-c", "copy"]
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0  # без чёрного окна консоли


def run_ff(cmd, j, jid, dur, base=0, span=99):  # запускает ffmpeg и переводит его прогресс в проценты
    try:
        p = PROCS[jid] = subprocess.Popen([FFMPEG, "-y", "-nostdin", "-loglevel", "error", "-progress", "pipe:1", "-nostats"] + cmd,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                          errors="replace", creationflags=FLAGS)
    except FileNotFoundError:
        raise Fatal("ffmpeg не найден (запусти установщик ещё раз)")
    tail = deque(maxlen=4)
    for line in p.stdout:
        m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
        if m:
            j["pct"] = base + min(1, int(m.group(1)) / 1e6 / dur) * span
        elif not re.fullmatch(r"[a-z_0-9]+=\S*", line.strip()):
            tail.append(line.strip())
    p.wait()
    if j["stop"]:
        raise Cancelled
    if p.returncode:
        raise RuntimeError(" ".join(tail) or f"ffmpeg завершился с кодом {p.returncode}")


def fetch(url, dest, headers, j, prog):  # один сегмент: до 10 попыток, обрыв на доли секунды не страшен
    if os.path.exists(dest):  # уже скачан раньше (повтор после обрыва или пауза)
        prog[dest] = 1.0
        return
    for n in range(10):
        if j["stop"]:
            raise Cancelled
        prog[dest] = 0.0
        try:
            with S.get(url, headers=headers, timeout=(10, 30), stream=True) as r:
                if r.status_code in (401, 403, 404, 410):
                    raise RuntimeError(f"HTTP {r.status_code}")
                r.raise_for_status()
                total, got = int(r.headers.get("Content-Length") or 0), 0
                with open(dest + ".part", "wb") as f:
                    for chunk in r.iter_content(65536):
                        if j["stop"]:
                            raise Cancelled
                        f.write(chunk)
                        got += len(chunk)
                        if total:
                            prog[dest] = min(0.99, got / total)  # доля сегмента -> плавный прогресс
            os.replace(dest + ".part", dest)
            prog[dest] = 1.0
            return
        except requests.RequestException:
            time.sleep(min(0.3 * 2 ** n, 8))
    raise RuntimeError("нет связи")


def seg_cut(j, jid, inp, path):  # HLS: сами качаем только нужные сегменты параллельно (с повторами), потом собираем
    a, b = j["a"], j["b"]
    r = S.get(inp["url"], headers=inp["headers"], timeout=(10, 30))
    r.raise_for_status()
    if "#EXT-X-STREAM-INF" in r.text or "#EXT-X-BYTERANGE" in r.text or re.search(r"#EXT-X-KEY:(?!METHOD=NONE)", r.text):
        return False  # мастер-плейлист, шифрование и т.п. — отдаём ffmpeg
    segs, t, dur, init = [], 0.0, None, None
    for line in r.text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            dur = float(line[8:].split(",")[0])
        elif line.startswith("#EXT-X-MAP:"):
            init = urljoin(r.url, re.search(r'URI="([^"]+)"', line).group(1))
        elif line and not line.startswith("#") and dur is not None:
            segs.append((t, dur, urljoin(r.url, line)))
            t, dur = t + dur, None
    sel = [i for i, s in enumerate(segs) if s[0] + s[1] > a and s[0] < b]
    if not sel:
        raise RuntimeError("в записи нет такого отрезка")
    tmp = os.path.join(PARTS, jid)
    os.makedirs(tmp, exist_ok=True)
    files = ([os.path.join(tmp, "init")] if init else []) + [os.path.join(tmp, f"{i:06d}") for i in sel]
    urls = ([init] if init else []) + [segs[i][2] for i in sel]
    prog = PROG[jid] = {f: 0.0 for f in files}
    futs = [POOL.submit(fetch, u, f, inp["headers"], j, prog) for u, f in zip(urls, files)]
    try:
        for fut in as_completed(futs):
            fut.result()
    except BaseException:
        for fut in futs:
            fut.cancel()
        wait(futs)  # дождаться уже идущих загрузок, чтобы повтор не писал в те же файлы
        raise
    PROG.pop(jid, None)
    j["pct"] = 95
    joined = os.path.join(tmp, "joined." + ("mp4" if init else "ts"))
    with open(joined, "wb") as out:
        for f in files:
            with open(f, "rb") as src:
                shutil.copyfileobj(src, out)
    j.update(status="Собираю файл…")
    off = max(0, a - segs[sel[0]][0])
    run_ff(["-ss", f"{off:.3f}", "-i", joined, "-t", f"{b - a:.3f}"] + CODEC(j["precise"]) +
           ["-avoid_negative_ts", "make_zero", "-movflags", "+faststart", path], j, jid, b - a, 95, 4)
    return True


def ffmpeg_cut(j, jid, inputs, path):  # запасной путь (не-HLS, YouTube и т.п.): ffmpeg сам переподключается
    a, b, cmd = j["a"], j["b"], []
    for i in inputs:
        hdr = "".join(f"{k}: {v}\r\n" for k, v in i["headers"].items())
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_on_network_error", "1", "-reconnect_delay_max", "10",
                "-rw_timeout", "20000000", "-headers", hdr, "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", i["url"]]
    if len(inputs) > 1:
        cmd += ["-map", "0:v:0", "-map", "1:a:0"]
    run_ff(cmd + CODEC(j["precise"]) + ["-movflags", "+faststart", path], j, jid, b - a)


def probe(path):  # размер, fps, длительность и наличие звука — из вывода ffmpeg -i
    t = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=FLAGS).stderr
    d, v, f = re.search(r"Duration: (\d+):(\d+):([\d.]+)", t), re.search(r",\s*(\d{2,5})x(\d{2,5})", t), re.search(r"([\d.]+) fps", t)
    if not (d and v):
        raise RuntimeError(f"не удалось прочитать видео: {os.path.basename(path)}")
    return {"w": int(v[1]), "h": int(v[2]), "fps": float(f[1]) if f else 30.0, "audio": "Audio:" in t,
            "dur": int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3])}


def compose(j, jid, path):  # заставка/реклама + клип + концовка -> один файл (всё приводится к параметрам клипа)
    parts = list(j["pre"]) + [path] + list(j["post"])
    info = [probe(p) for p in parts]
    c = info[len(j["pre"])]
    W, H, F = c["w"] // 2 * 2, c["h"] // 2 * 2, round(c["fps"], 3)
    cmd, ch = [], []
    for n, i in enumerate(info):
        cmd += ["-i", parts[n]]
        ch.append(f"[{n}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={F},format=yuv420p[v{n}]")
        src = f"[{n}:a]aresample=48000" if i["audio"] else f"anullsrc=r=48000:cl=stereo,atrim=duration={i['dur']:.3f}"
        ch.append(f"{src},aformat=sample_fmts=fltp:channel_layouts=stereo[a{n}]")
    ch.append("".join(f"[v{n}][a{n}]" for n in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=1[v][a]")
    tmp = path + ".tmp.mp4"
    run_ff(cmd + ["-filter_complex", ";".join(ch), "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                  "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", tmp], j, jid, sum(i["dur"] for i in info))
    os.replace(tmp, path)


def youtube_upload(path, title, privacy, progress, stop):
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    scopes, tok = ["https://www.googleapis.com/auth/youtube.upload"], os.path.join(BASE, "token.json")
    cr = Credentials.from_authorized_user_file(tok, scopes) if os.path.exists(tok) else None
    if not cr or not cr.valid:
        if cr and cr.expired and cr.refresh_token:
            cr.refresh(Request())
        else:  # первый запуск: откроется браузер для входа в Google
            cr = InstalledAppFlow.from_client_secrets_file(os.path.join(BASE, "client_secret.json"), scopes).run_local_server(port=0)
        open(tok, "w").write(cr.to_json())
    body = {"snippet": {"title": title[:100], "categoryId": "20"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
    req = build("youtube", "v3", credentials=cr).videos().insert(
        part="snippet,status", body=body, media_body=MediaFileUpload(path, chunksize=8 << 20, resumable=True))
    resp = None
    while resp is None:
        if stop():
            raise Cancelled
        st, resp = req.next_chunk()
        if st:
            progress(st.progress() * 100)
    return "https://youtu.be/" + resp["id"]


def run_job(jid):
    j = JOBS[jid]
    path = os.path.join(OUT, re.sub(r'[\\/:*?"<>|%]', "_", j["title"])[:80] + f"_{jid}.mp4")
    held = False
    try:
        while not held:  # ждём свободный слот (пауза/отмена работают и в очереди)
            held = SEM.acquire(timeout=0.5)
            if j["stop"]:
                raise Cancelled
        j["state"] = "download"
        for attempt in range(1, 9):  # обрыв связи: ждём и продолжаем, уже скачанные сегменты не качаются заново
            j["status"] = "Скачиваю"
            try:
                if j["sid"] not in STREAMS:  # после паузы/обрыва/перезапуска берём свежую ссылку на поток
                    j["sid"] = load_stream(j["url"])[0]
                dl = STREAMS[j["sid"]]["dl"]
                if not (len(dl) == 1 and dl[0]["hls"] and seg_cut(j, jid, dl[0], path)):
                    ffmpeg_cut(j, jid, dl, path)
                break
            except (Cancelled, Fatal):
                raise
            except Exception:
                if attempt == 8:
                    raise
                j.update(status=f"Обрыв связи, повтор {attempt}/8…", sid="")
                for _ in range(min(attempt * 8, 40)):
                    if j["stop"]:
                        raise Cancelled
                    time.sleep(0.5)
        if j["stop"]:
            raise Cancelled
        if j.get("pre") or j.get("post"):
            j.update(status="Склеиваю с заставкой и концовкой", pct=0)
            compose(j, jid, path)
        if j["upload"]:
            j.update(state="upload", status="Загружаю на YouTube", pct=0)
            j["link"] = youtube_upload(path, j["title"], j["privacy"], lambda p: j.update(pct=p), lambda: j["stop"])
        j.update(state="done", status="Готово", pct=100)
    except Cancelled:
        if j["state"] == "download":  # недокачанный файл удаляем; скачанные сегменты при паузе остаются
            for f in (path, path + ".tmp.mp4"):
                try: os.remove(f)
                except OSError: pass
        paused = j["stop"] == "pause"
        j.update(state="paused" if paused else "canceled", status="Пауза" if paused else "Отменено", pct=0 if paused else j["pct"])
    except Exception as e:
        j.update(state="error", status=f"Ошибка: {e}"[:140])
    finally:
        if held:
            SEM.release()
        PROG.pop(jid, None)
        if j["state"] != "paused":
            shutil.rmtree(os.path.join(PARTS, jid), ignore_errors=True)
        save()


def start(j):
    j.update(state="queued", status="В очереди", pct=0, stop="")
    save()
    threading.Thread(target=run_job, args=(j["id"],), daemon=True).start()


def stop_job(j, how):
    j.update(stop=how, status="Останавливаю…")
    p = PROCS.get(j["id"])
    if p and p.poll() is None:
        p.terminate()


@app.post("/api/clips")
def clips():
    d = request.json
    for c in d["clips"]:
        jid = uuid.uuid4().hex[:8]
        JOBS[jid] = {"id": jid, "title": c["title"], "state": "queued", "status": "", "pct": 0, "link": None, "stop": "",
                     "url": STREAMS[d["sid"]]["page"], "sid": d["sid"], "a": c["a"], "b": c["b"],
                     "precise": d["precise"], "upload": d["upload"], "privacy": d["privacy"],
                     "pre": [x["path"] for x in get_set()["pre"]], "post": [x["path"] for x in get_set()["post"]]}
        start(JOBS[jid])
    return jsonify(ok=True)


@app.post("/api/pause/<jid>")
def pause(jid):
    j = JOBS.get(jid)
    if j and j["state"] in ("queued", "download"):
        stop_job(j, "pause")
    return jsonify(ok=True)


@app.post("/api/resume/<jid>")  # вырезка начинает скачиваться заново
def resume(jid):
    j = JOBS.get(jid)
    if j and j["state"] == "paused":
        j["sid"] = ""
        start(j)
    return jsonify(ok=True)


@app.post("/api/cancel/<jid>")  # активную задачу отменяет, остальные убирает из списка
def cancel(jid):
    j = JOBS.get(jid)
    if j and j["state"] in ACTIVE:
        stop_job(j, "cancel")
    else:
        JOBS.pop(jid, None)
        shutil.rmtree(os.path.join(PARTS, jid), ignore_errors=True)
        save()
    return jsonify(ok=True)


def eta(x):  # оставшееся время (сек) по сглаженной скорости прогресса
    now, e = time.time(), ETA.get(x["id"])
    if x["state"] not in ("download", "upload"):
        ETA.pop(x["id"], None)
        return None
    if not e or e[3] != x["state"] or x["pct"] < e[1]:
        ETA[x["id"]] = [now, x["pct"], 0.0, x["state"]]
        return None
    if now - e[0] >= 0.5:
        inst = (x["pct"] - e[1]) / (now - e[0])
        e[2] = inst if e[2] == 0 else 0.85 * e[2] + 0.15 * inst
        e[0], e[1] = now, x["pct"]
    return round((100 - x["pct"]) / e[2]) if e[2] > 0.01 else None


def get_set():  # заставки и концовки (переживают перезапуск)
    try:
        return json.load(open(SETTINGS, encoding="utf-8"))
    except (OSError, ValueError):
        return {"pre": [], "post": []}


def put_set(s):
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False)


@app.get("/api/frags")
def frags():
    return jsonify(get_set())


@app.post("/api/frags/<where>")  # тело запроса — сам видеофайл
def add_frag(where):
    if where not in ("pre", "post"):
        return "", 404
    name, fid = request.args.get("name", "video.mp4"), uuid.uuid4().hex[:8]
    os.makedirs(FRAGS, exist_ok=True)
    path = os.path.join(FRAGS, fid + "_" + re.sub(r'[\\/:*?"<>|]', "_", name))
    with open(path, "wb") as f:
        shutil.copyfileobj(request.stream, f, 1 << 20)
    s = get_set()
    s[where].append({"id": fid, "name": name, "path": path})
    put_set(s)
    return jsonify(s)


@app.post("/api/frags/<where>/<fid>/delete")
def del_frag(where, fid):
    s = get_set()
    for x in s.get(where, []):
        busy = any(x["path"] in j.get("pre", []) + j.get("post", []) for j in JOBS.values() if j["state"] in ("queued", "download", "paused"))
        if x["id"] == fid and not busy:
            try: os.remove(x["path"])
            except OSError: pass
    s[where] = [x for x in s.get(where, []) if x["id"] != fid]
    put_set(s)
    return jsonify(s)


@app.get("/api/notes")
def notes_get():
    try:
        return jsonify(json.load(open(NOTES, encoding="utf-8")))
    except (OSError, ValueError):
        return jsonify([])


@app.post("/api/notes")
def notes_put():
    with open(NOTES, "w", encoding="utf-8") as f:
        json.dump(request.json, f, ensure_ascii=False)
    return "", 204


@app.post("/api/open")  # открыть папку с готовыми клипами
def open_clips():
    if os.name == "nt":
        os.startfile(OUT)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", OUT])
    return "", 204


@app.get("/api/jobs")  # его же опрашивает окно: так сервер знает, что программа открыта
def jobs():
    LAST[0] = time.time()
    out = [dict(x) for x in list(JOBS.values())]
    for x in out:
        pr = PROG.get(x["id"])
        if pr:
            x["pct"] = sum(pr.values()) / len(pr) * 95
        x["eta"] = eta(x)
    return jsonify(out)


@app.post("/api/bye")  # окно закрыто: через ~10 сек выходим (если не обновили страницу)
def bye():
    LAST[0] = min(LAST[0], time.time() - 170)
    return "", 204


def watchdog():  # закрываем программу, когда окно закрыто и скачиваний нет
    while True:
        time.sleep(2)
        if time.time() - LAST[0] > 180 and not any(j["state"] in ACTIVE for j in list(JOBS.values())):
            os._exit(0)


def open_window():  # окно без вкладок и адресной строки (Edge/Chrome в режиме приложения)
    url = "http://127.0.0.1:5000"
    for p in (r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe", r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
              r"%ProgramFiles%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
              r"%LocalAppData%\Google\Chrome\Application\chrome.exe"):
        p = os.path.expandvars(p)
        if os.path.exists(p):
            subprocess.Popen([p, f"--app={url}", "--window-size=1200,900"])
            return
    webbrowser.open(url)


if __name__ == "__main__":
    with socket.socket() as s:
        busy = s.connect_ex(("127.0.0.1", 5000)) == 0
    if busy:  # программа уже запущена — просто открываем ещё одно окно
        open_window()
    else:
        load_paused()
        threading.Thread(target=watchdog, daemon=True).start()
        threading.Timer(1, open_window).start()
        app.run(port=5000, threaded=True)

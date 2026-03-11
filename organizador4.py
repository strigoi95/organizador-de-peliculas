#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ORGANIZADOR DE PELÍCULAS v5.0
Novedades:
  - Notificaciones nativas Windows (plyer o win10toast o ctypes fallback)
  - Estadísticas: películas organizadas, GB movidos, carpeta más activa
  - Historial completo con opción de deshacer
  - Soporte series: detecta SxxExx y organiza en subcarpetas de temporada
  - Galería visual de carpetas con pósters
  - Renombrado masivo de carpeta existente
  - Minimizar a bandeja del sistema (pystray o fallback)
  - Cola visible de archivos pendientes
  - Modo automático configurable (mover sin preguntar si confianza alta)
"""

import os, re, shutil, time, logging, json, threading, queue
import urllib.request, urllib.parse, io, sys, subprocess
from datetime import datetime
from tkinter import *
from tkinter import ttk, messagebox, filedialog, simpledialog
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# ── Dependencias opcionales ───────────────────────────────────────────────────
try:
    from tmdbv3api import TMDb, Movie as TMDbMovie
    TMDB_AVAILABLE = True
except ImportError:
    TMDB_AVAILABLE = False

try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

try:
    from plyer import notification as plyer_notif
    NOTIF = 'plyer'
except ImportError:
    try:
        from win10toast import ToastNotifier
        _toaster = ToastNotifier()
        NOTIF = 'win10toast'
    except ImportError:
        NOTIF = 'ctypes'   # fallback: MessageBeep o nada

try:
    import pystray
    from PIL import Image as PilImage
    TRAY = True
except ImportError:
    TRAY = False

# ── Archivos de datos ────────────────────────────────────────────────────────
CONFIG_FILE  = "config_peliculas.json"
RULES_FILE   = "reglas_peliculas.json"
HISTORY_FILE = "historial_peliculas.json"
STATS_FILE   = "estadisticas_peliculas.json"
LOG_FILE     = "organizador.log"

VIDEO_EXT = ('.mp4','.mkv','.avi','.mov','.m4v','.wmv','.flv','.mpg','.mpeg')
SUBS_EXT  = ('.srt','.sub','.idx','.ass','.ssa')
SERIES_RE = re.compile(r'[Ss](\d{1,2})[Ee](\d{1,2})')

RUIDO = [
    r'bluray',r'webrip',r'hdrip',r'dvdrip',r'brrip',r'x264',r'x265',
    r'h264',r'h265',r'aac',r'ac3',r'5\.1',r'castellano',r'subtitulado',
    r'www\.[^\s]+',r'1080p',r'720p',r'480p',r'2160p',r'4k',r'microhd',
    r'xvid',r'divx',r'hevc',r'remux',r'proper',r'repack',r'hdtv',
    r'extended',r'theatrical',r'unrated',r'blu-ray',r'hd-tv',
]

# ═════════════════════════════════════════════════════════════════════════════
#  UTILIDADES
# ═════════════════════════════════════════════════════════════════════════════

def fmt_size(n):
    for u,t in [("GB",1<<30),("MB",1<<20),("KB",1<<10)]:
        if n>=t: return f"{n/t:.2f} {u}"
    return f"{n} B"

def clean_name(fn):
    n = os.path.splitext(fn)[0]
    n = re.sub(r'[._]',' ',n)
    n = re.sub(r'\[.*?\]|\(.*?\)','',n)
    for p in RUIDO: n = re.sub(r'(?i)\b'+p+r'\b','',n)
    n = re.sub(r'\b(19|20)\d{2}\b','',n)
    # Quitar parte de serie si existe
    n = SERIES_RE.sub('', n)
    return re.sub(r'\s+',' ',n).strip()

def safe_fn(n): return re.sub(r'[<>:"/\\|?*]','',n).strip()

def get_year(fn):
    m = re.search(r'\b(19[5-9]\d|20[0-2]\d)\b', fn)
    return m.group(1) if m else ''

def detect_series(fn):
    """Devuelve (show_name, season, episode) o None si no es serie."""
    m = SERIES_RE.search(fn)
    if not m: return None
    season, episode = int(m.group(1)), int(m.group(2))
    before = fn[:m.start()]
    show = re.sub(r'[._]',' ', before)
    for p in RUIDO: show = re.sub(r'(?i)\b'+p+r'\b','',show)
    show = re.sub(r'\s+',' ', show).strip()
    return show, season, episode

def cargar_json(path, default):
    try:
        if os.path.exists(path):
            with open(path,'r',encoding='utf-8') as f: return json.load(f)
    except: pass
    return default

def guardar_json(path, data):
    with open(path,'w',encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def cargar_reglas():   return cargar_json(RULES_FILE, {})
def guardar_reglas(r): guardar_json(RULES_FILE, r)

def is_stable(fp, wait=3, checks=2):
    try:
        s = os.path.getsize(fp)
        for _ in range(checks-1):
            time.sleep(wait); ns = os.path.getsize(fp)
            if ns != s: return False
            s = ns
        return True
    except: return False

def copy_cb(src, dst, cb=None):
    try:
        total = os.path.getsize(src); done = 0
        with open(src,'rb') as s, open(dst,'wb') as d:
            while True:
                buf = s.read(1<<20)
                if not buf: break
                d.write(buf); done += len(buf)
                if cb: cb(done, total)
        shutil.copystat(src, dst); os.remove(src); return True
    except Exception as e:
        logging.error(f"copy: {e}")
        try: os.remove(dst)
        except: pass
        return False

def move_cb(src, dst, cb=None, tries=4, delay=2):
    for i in range(1, tries+1):
        try:
            if os.path.exists(dst): return copy_cb(src, dst, cb)
            os.rename(src, dst)
            if cb:
                sz = os.path.getsize(dst); cb(sz, sz)
            return True
        except (PermissionError, OSError):
            if i < tries: time.sleep(delay)
            else: return copy_cb(src, dst, cb)
    return False

# ═════════════════════════════════════════════════════════════════════════════
#  NOTIFICACIONES
# ═════════════════════════════════════════════════════════════════════════════

def notificar(titulo, mensaje):
    try:
        if NOTIF == 'plyer':
            plyer_notif.notify(title=titulo, message=mensaje,
                               app_name="Organizador Películas", timeout=5)
        elif NOTIF == 'win10toast':
            threading.Thread(
                target=lambda: _toaster.show_toast(titulo, mensaje, duration=5),
                daemon=True).start()
        else:
            # Fallback ctypes balloon (Windows)
            import ctypes
            ctypes.windll.user32.MessageBeep(0)
    except: pass

# ═════════════════════════════════════════════════════════════════════════════
#  HISTORIAL Y ESTADÍSTICAS
# ═════════════════════════════════════════════════════════════════════════════

def cargar_historial(): return cargar_json(HISTORY_FILE, [])
def cargar_stats():     return cargar_json(STATS_FILE, {
    'total_peliculas': 0, 'total_series': 0,
    'bytes_movidos': 0, 'carpetas': {}
})

def registrar_movimiento(titulo, src, dst, size_bytes, es_serie=False):
    h = cargar_historial()
    h.insert(0, {
        'titulo': titulo, 'src': src, 'dst': dst,
        'size': size_bytes, 'fecha': datetime.now().isoformat(),
        'serie': es_serie
    })
    h = h[:200]   # mantener solo los últimos 200
    guardar_json(HISTORY_FILE, h)

    s = cargar_stats()
    if es_serie: s['total_series'] = s.get('total_series',0) + 1
    else:        s['total_peliculas'] = s.get('total_peliculas',0) + 1
    s['bytes_movidos'] = s.get('bytes_movidos',0) + size_bytes
    carpeta = os.path.basename(os.path.dirname(dst))
    s.setdefault('carpetas', {})[carpeta] = s['carpetas'].get(carpeta,0) + 1
    guardar_json(STATS_FILE, s)

def deshacer_ultimo():
    h = cargar_historial()
    if not h: return None, "No hay movimientos en el historial."
    ultimo = h[0]
    src, dst = ultimo['src'], ultimo['dst']
    if not os.path.exists(dst):
        return None, f"El archivo ya no existe en destino:\n{dst}"
    try:
        os.makedirs(os.path.dirname(src), exist_ok=True)
        shutil.move(dst, src)
        h.pop(0)
        guardar_json(HISTORY_FILE, h)
        return ultimo, None
    except Exception as e:
        return None, str(e)

# ═════════════════════════════════════════════════════════════════════════════
#  TEMA — APPLE macOS / iOS DARK
#  Paleta exacta del Apple Human Interface Guidelines (macOS Sonoma Dark Mode)
# ═════════════════════════════════════════════════════════════════════════════
import platform

# Fuente: SF Pro en Mac, Segoe UI en Windows (la más cercana)
_FONT = "Segoe UI" if platform.system() == "Windows" else "SF Pro Display"
_MONO = "Cascadia Code" if platform.system() == "Windows" else "SF Mono"

def _f(size, weight="normal"): return (_FONT, size, weight)
def _m(size):                   return (_MONO, size)

D = {
    # Capas de fondo — macOS usa exactamente estos 3 grises
    "bg":       "#1c1c1e",   # systemBackground          — negro Apple
    "surface":  "#2c2c2e",   # secondarySystemBackground — gris elevado
    "surface2": "#3a3a3c",   # tertiarySystemBackground
    "surface3": "#48484a",   # hover / selección activa

    # Acento — systemBlue de iOS/macOS
    "accent":   "#0a84ff",   # azul Apple oscuro
    "accent2":  "#0071e3",   # hover (el azul de apple.com)

    # Colores de sistema Apple
    "green":    "#30d158",   # systemGreen
    "red":      "#ff453a",   # systemRed
    "orange":   "#ff9f0a",   # systemOrange
    "warn":     "#ffd60a",   # systemYellow

    # Texto — Apple define 4 niveles de opacidad sobre negro
    "text":     "#ffffff",   # label           — blanco puro
    "text2":    "#ebebeb",   # secondaryLabel  — blanco suavizado
    "text3":    "#8e8e93",   # tertiaryLabel   — gris medio Apple
    "text4":    "#48484a",   # quaternaryLabel — gris oscuro

    # Separadores (casi invisibles, estilo Apple)
    "sep":      "#38383a",
    "border":   "#3d3d3f",

    # Campos de texto
    "entry":    "#1c1c1e",
    "sel":      "#0a84ff",
}


def aplicar_tema(root):
    """
    Aplica el sistema de diseño Apple (macOS Sonoma Dark) sobre ttk.
    Base: tema 'clam' — único en Windows que permite override total de colores.
    """
    st = ttk.Style(root)
    st.theme_use('clam')

    # ── Base global ──────────────────────────────────────────────────────────
    st.configure('.',
        background       = D["bg"],
        foreground       = D["text"],
        fieldbackground  = D["entry"],
        bordercolor      = D["border"],
        troughcolor      = D["surface"],
        selectbackground = D["sel"],
        selectforeground = D["text"],
        insertcolor      = D["accent"],
        font             = _f(10))

    # ── Frame ────────────────────────────────────────────────────────────────
    st.configure('TFrame', background=D["bg"])

    # ── LabelFrame — "grouped list" de macOS ─────────────────────────────────
    st.configure('TLabelframe',
        background  = D["bg"],
        bordercolor = D["sep"],
        relief      = 'groove',
        borderwidth = 1)
    st.configure('TLabelframe.Label',
        background  = D["bg"],
        foreground  = D["text3"],
        font        = _f(9, "bold"))

    # ── Labels ───────────────────────────────────────────────────────────────
    st.configure('TLabel',
        background = D["bg"],
        foreground = D["text"],
        font       = _f(10))

    # ── Buttons — iOS "filled" style ─────────────────────────────────────────
    # Normal: gris oscuro
    st.configure('TButton',
        background  = D["surface2"],
        foreground  = D["text"],
        bordercolor = D["border"],
        focuscolor  = D["accent"],
        padding     = (14, 7),
        font        = _f(10),
        relief      = 'flat')
    st.map('TButton',
        background = [('active',   D["surface3"]),
                      ('disabled', D["surface"])],
        foreground = [('disabled', D["text4"])])

    # Primario: azul Apple
    st.configure('Accent.TButton',
        background  = D["accent"],
        foreground  = D["text"],
        bordercolor = D["accent"],
        focuscolor  = D["accent2"],
        padding     = (14, 7),
        font        = _f(10, "bold"),
        relief      = 'flat')
    st.map('Accent.TButton',
        background = [('active',   D["accent2"]),
                      ('disabled', D["surface2"])],
        foreground = [('disabled', D["text3"])])

    # Destructivo: rojo Apple
    st.configure('Danger.TButton',
        background  = D["red"],
        foreground  = D["text"],
        bordercolor = D["red"],
        padding     = (14, 7),
        font        = _f(10),
        relief      = 'flat')
    st.map('Danger.TButton',
        background = [('active', '#cc3830')])

    # ── Entry — iOS text field ────────────────────────────────────────────────
    st.configure('TEntry',
        fieldbackground  = D["surface"],
        foreground       = D["text"],
        bordercolor      = D["border"],
        insertcolor      = D["accent"],
        selectbackground = D["sel"],
        padding          = (10, 7),
        font             = _f(10),
        relief           = 'flat')
    st.map('TEntry',
        bordercolor     = [('focus', D["accent"])],
        fieldbackground = [('focus', D["surface2"])])

    # ── Combobox ──────────────────────────────────────────────────────────────
    st.configure('TCombobox',
        fieldbackground = D["surface"],
        foreground      = D["text"],
        background      = D["surface2"],
        arrowcolor      = D["text3"],
        bordercolor     = D["border"],
        padding         = (10, 7),
        font            = _f(10))
    st.map('TCombobox',
        fieldbackground = [('readonly', D["surface"])],
        arrowcolor      = [('active',   D["accent"])])

    # ── Notebook — macOS tab bar ──────────────────────────────────────────────
    st.configure('TNotebook',
        background  = D["surface"],
        bordercolor = D["sep"],
        tabmargins  = [0, 0, 0, 0])
    st.configure('TNotebook.Tab',
        background  = D["surface"],
        foreground  = D["text3"],
        padding     = (16, 8),
        font        = _f(10),
        bordercolor = D["sep"])
    st.map('TNotebook.Tab',
        background = [('selected', D["bg"])],
        foreground = [('selected', D["accent"])],
        expand     = [('selected', [1, 1, 1, 0])])

    # ── Treeview — macOS List View ────────────────────────────────────────────
    st.configure('Treeview',
        background      = D["surface"],
        foreground      = D["text"],
        fieldbackground = D["surface"],
        bordercolor     = D["sep"],
        rowheight       = 30,
        font            = _f(10))
    st.configure('Treeview.Heading',
        background  = D["surface2"],
        foreground  = D["text3"],
        bordercolor = D["sep"],
        font        = _f(9, "bold"),
        padding     = (8, 6),
        relief      = 'flat')
    st.map('Treeview',
        background = [('selected', D["surface3"])],
        foreground = [('selected', D["text"])])
    st.map('Treeview.Heading',
        background = [('active', D["surface3"])])

    # ── Scrollbar — macOS: delgada y casi invisible ───────────────────────────
    st.configure('TScrollbar',
        background  = D["surface3"],
        troughcolor = D["surface"],
        bordercolor = D["surface"],
        arrowcolor  = D["surface"],   # flechas invisibles (estilo macOS)
        relief      = 'flat',
        width       = 8)
    st.map('TScrollbar',
        background = [('active', D["text3"])])

    # ── Progressbar ───────────────────────────────────────────────────────────
    st.configure('TProgressbar',
        background  = D["accent"],
        troughcolor = D["surface2"],
        bordercolor = D["surface2"],
        thickness   = 4)

    # ── Separator ─────────────────────────────────────────────────────────────
    st.configure('TSeparator', background=D["sep"])

    # ── Checkbutton ───────────────────────────────────────────────────────────
    st.configure('TCheckbutton',
        background = D["bg"],
        foreground = D["text"],
        font       = _f(10))
    st.map('TCheckbutton',
        background = [('active', D["bg"])],
        foreground = [('active', D["text"])])

    root.configure(bg=D["bg"])


def tematizar_tk(widget):
    """Aplica el tema Apple a widgets tk clásicos recursivamente."""
    cls = widget.winfo_class()
    try:
        if cls in ('Frame', 'Canvas'):
            widget.configure(bg=D["bg"])
        elif cls == 'Toplevel':
            widget.configure(bg=D["bg"])
        elif cls == 'Label':
            widget.configure(bg=D["bg"], fg=D["text"], font=_f(10))
        elif cls == 'Entry':
            widget.configure(
                bg=D["surface"], fg=D["text"],
                insertbackground=D["accent"],
                selectbackground=D["sel"],
                selectforeground=D["text"],
                relief='flat', bd=6,
                font=_f(10),
                highlightthickness=1,
                highlightcolor=D["accent"],
                highlightbackground=D["border"])
        elif cls == 'Button':
            widget.configure(
                bg=D["surface2"], fg=D["text"],
                activebackground=D["surface3"],
                activeforeground=D["text"],
                relief='flat', bd=0,
                padx=14, pady=7,
                cursor='hand2',
                font=_f(10))
        elif cls == 'Listbox':
            widget.configure(
                bg=D["surface"], fg=D["text"],
                selectbackground=D["surface3"],
                selectforeground=D["text"],
                activestyle='none',
                relief='flat', bd=0,
                font=_f(10),
                highlightthickness=1,
                highlightcolor=D["accent"],
                highlightbackground=D["sep"])
        elif cls == 'Scrollbar':
            widget.configure(
                bg=D["surface3"],
                troughcolor=D["surface"],
                activebackground=D["text3"],
                relief='flat', bd=0,
                width=8)
        elif cls == 'Text':
            widget.configure(
                bg=D["surface"], fg=D["text"],
                insertbackground=D["accent"],
                selectbackground=D["surface3"],
                selectforeground=D["text"],
                relief='flat', bd=0,
                font=_m(9),
                highlightthickness=1,
                highlightcolor=D["accent"],
                highlightbackground=D["sep"])
        elif cls == 'Menu':
            widget.configure(
                bg=D["surface2"], fg=D["text"],
                activebackground=D["accent"],
                activeforeground=D["text"],
                font=_f(10),
                bd=0, tearoff=0)
    except: pass
    for child in widget.winfo_children():
        tematizar_tk(child)


class QH(logging.Handler):
    def __init__(self, q): super().__init__(); self.q = q
    def emit(self, r): self.q.put(self.format(r))

# ═════════════════════════════════════════════════════════════════════════════
#  DIÁLOGO DE DESTINO
# ═════════════════════════════════════════════════════════════════════════════

class DestinoDialog:
    def __init__(self, root, titulo, año, archivo, tamaño,
                 fuente, poster_img, carpetas, dest_root, app):
        self.result    = None
        self._root     = root
        self._dest     = dest_root
        self._carpetas = list(carpetas)
        self._app      = app

        w = Toplevel(root)
        w.withdraw()
        w.title("Destino de la película")
        w.transient(root)
        w.resizable(True, True)
        w.configure(bg=D["bg"])
        w.protocol("WM_DELETE_WINDOW", lambda: self._done(w, None))
        self._w = w

        # Póster + info
        top = Frame(w, bg=D["bg"]); top.pack(fill=X, padx=12, pady=8)
        if poster_img and PIL_AVAILABLE:
            pl = Label(top, image=poster_img, relief="groove",
                       bg=D["surface"], bd=2)
            pl._img = poster_img
            pl.pack(side=LEFT, padx=(0,12), anchor=N)
        else:
            Label(top, text="[sin póster]", width=14, height=9,
                  relief="groove", anchor=CENTER,
                  bg=D["surface"], fg=D["text2"]).pack(
                side=LEFT, padx=(0,12), anchor=N)

        info = Frame(top, bg=D["bg"]); info.pack(side=LEFT, fill=BOTH, expand=True)
        for lbl, val in [("Título:", titulo), ("Año:", año or "—"),
                          ("Archivo:", archivo[:55]), ("Tamaño:", tamaño),
                          ("Fuente:", fuente)]:
            r = Frame(info, bg=D["bg"]); r.pack(fill=X, pady=2)
            Label(r, text=lbl, width=9, anchor=W,
                  font=_f(9, "bold"),
                  bg=D["bg"], fg=D["text3"]).pack(side=LEFT)
            Label(r, text=str(val), anchor=W,
                  font=_f(10), wraplength=380,
                  bg=D["bg"], fg=D["text"]).pack(side=LEFT)

        Frame(info, height=1, bg=D["sep"]).pack(fill=X, pady=8)
        sr = Frame(info, bg=D["bg"]); sr.pack(fill=X)
        Label(sr, text="Rebuscar:", font=_f(9),
              bg=D["bg"], fg=D["text3"]).pack(side=LEFT, padx=(0,6))
        self._sv = StringVar(value=titulo)
        Entry(sr, textvariable=self._sv, font=_f(10),
              bg=D["surface"], fg=D["text"], insertbackground=D["accent"],
              relief='flat', bd=6,
              selectbackground=D["sel"]).pack(side=LEFT, fill=X, expand=True)
        Button(sr, text="Buscar", command=lambda: self._rebuscar(top),
               font=_f(9), bg=D["surface2"], fg=D["accent"],
               activebackground=D["surface3"], activeforeground=D["accent"],
               relief='flat', bd=0, padx=10, pady=4,
               cursor='hand2').pack(side=LEFT, padx=(6,0))

        # Lista
        Frame(w, height=1, bg=D["sep"]).pack(fill=X, padx=12)
        Label(w, text="Selecciona carpeta destino:",
              font=_f(9, "bold"),
              bg=D["bg"], fg=D["text3"]).pack(anchor=W, padx=16, pady=(10,2))
        fr = Frame(w, bg=D["bg"]); fr.pack(fill=X, padx=16, pady=2)
        Label(fr, text="Filtrar:", font=_f(9),
              bg=D["bg"], fg=D["text3"]).pack(side=LEFT, padx=(0,6))
        self._fv = StringVar()
        self._fv.trace_add('write', lambda *_: self._filtrar())
        Entry(fr, textvariable=self._fv, font=_f(10),
              bg=D["surface"], fg=D["text"], insertbackground=D["accent"],
              relief='flat', bd=6,
              selectbackground=D["sel"]).pack(side=LEFT, fill=X, expand=True)

        lf = Frame(w, bg=D["bg"]); lf.pack(fill=BOTH, expand=True, padx=16, pady=6)
        sb = Scrollbar(lf, orient=VERTICAL,
                       bg=D["surface3"], troughcolor=D["surface"],
                       activebackground=D["text3"], relief='flat', bd=0, width=8)
        self._lb = Listbox(lf, yscrollcommand=sb.set, font=_f(10),
                           selectmode=SINGLE, activestyle='none',
                           bg=D["surface"], fg=D["text"],
                           selectbackground=D["surface3"],
                           selectforeground=D["text"],
                           highlightthickness=1,
                           highlightcolor=D["accent"],
                           highlightbackground=D["sep"],
                           relief='flat', bd=0)
        sb.config(command=self._lb.yview)
        sb.pack(side=RIGHT, fill=Y); self._lb.pack(fill=BOTH, expand=True)
        self._lb.bind('<Double-Button-1>', lambda _: self._sel(w))
        self._poblar(self._carpetas)

        # Botones
        Frame(w, height=1, bg=D["sep"]).pack(fill=X, padx=12)
        bf = Frame(w, bg=D["bg"]); bf.pack(fill=X, padx=16, pady=6)

        def ap_btn(parent, text, cmd, primary=False, danger=False):
            if primary:
                bg, fg, abg = D["accent"],   D["text"], D["accent2"]
            elif danger:
                bg, fg, abg = D["surface2"], D["text3"], D["surface3"]
            else:
                bg, fg, abg = D["surface2"], D["text"],  D["surface3"]
            return Button(parent, text=text, command=cmd,
                          font=_f(9, "bold" if primary else "normal"),
                          bg=bg, fg=fg,
                          activebackground=abg, activeforeground=D["text"],
                          relief='flat', bd=0, padx=10, pady=4,
                          cursor='hand2')

        ap_btn(bf, "Seleccionar", lambda: self._sel(w),
               primary=True).pack(side=LEFT, padx=(0,8))
        ap_btn(bf, "+ Nueva carpeta",
               lambda: self._nueva(w)).pack(side=LEFT, padx=(0,8))
        ap_btn(bf, "Dejar pendiente",
               lambda: self._done(w,"Pendientes")).pack(side=LEFT)
        ap_btn(bf, "Cancelar",
               lambda: self._done(w,None), danger=True).pack(side=RIGHT)

        # Mostrar — fix Windows 11 negro
        w.update_idletasks()
        W2, H2 = 640, 530
        sw = root.winfo_screenwidth(); sh = root.winfo_screenheight()
        w.geometry(f"{W2}x{H2}+{(sw-W2)//2}+{(sh-H2)//2}")
        w.wm_attributes("-alpha", 0.0)
        w.deiconify(); w.update()
        w.wm_attributes("-alpha", 1.0)
        w.grab_set(); w.focus_force()
        root.wait_window(w)

    def _poblar(self, lst):
        self._lb.delete(0, END)
        for c in lst: self._lb.insert(END, c)

    def _filtrar(self):
        q = self._fv.get().lower()
        self._poblar([c for c in self._carpetas if q in c.lower()])

    def _sel(self, w):
        s = self._lb.curselection()
        if not s:
            messagebox.showwarning("Aviso","Selecciona una carpeta.",parent=w); return
        self._done(w, self._lb.get(s[0]))

    def _nueva(self, w):
        n = simpledialog.askstring("Nueva carpeta","Nombre:",parent=w)
        if n:
            n = safe_fn(n)
            try:
                os.makedirs(os.path.join(self._dest,n), exist_ok=True)
                self._done(w, n)
            except Exception as e:
                messagebox.showerror("Error",str(e),parent=w)

    def _done(self, w, val):
        self.result = val
        w.grab_release(); w.destroy()

    def _rebuscar(self, top_frame):
        q = self._sv.get().strip()
        if not q or not self._app: return
        def _t():
            r = self._app._tmdb_q(q) or self._app._omdb_q(q)
            if r:
                title, year, purl = r
                img = self._app._get_poster(purl)
                self._sv.set(title)
                self._app.logger.info(f"🔍 {title} ({year})")
                if img: self._w.after(0, lambda: self._upd_poster(top_frame, img))
        threading.Thread(target=_t, daemon=True).start()

    def _upd_poster(self, top_frame, img):
        for c in top_frame.winfo_children():
            if isinstance(c, Label) and hasattr(c,'_img'):
                c.configure(image=img); c._img = img; break

# ═════════════════════════════════════════════════════════════════════════════
#  BARRA DE PROGRESO
# ═════════════════════════════════════════════════════════════════════════════

class ProgBar(ttk.Frame):
    def __init__(self, parent, fn):
        super().__init__(parent); self.pack(fill=X, padx=6, pady=2)
        ttk.Label(self, text=fn[:55], font=("Segoe UI",9)).pack(anchor=W)
        self._bar = ttk.Progressbar(self, length=360, mode='determinate', maximum=100)
        self._bar.pack(fill=X, pady=2)
        self._sv = StringVar(value="Iniciando…")
        ttk.Label(self, textvariable=self._sv, font=("Segoe UI",8)).pack(anchor=E)
        self._t0 = time.time()

    def tick(self, done, total):
        if total<=0: return
        pct  = min(100, done*100/total)
        elap = max(time.time()-self._t0, 0.01)
        spd  = done/elap; rem = (total-done)/spd if spd else 0
        self._bar['value'] = pct
        self._sv.set(f"{fmt_size(done)}/{fmt_size(total)}  {pct:.0f}%  "
                     f"{spd/(1<<20):.1f}MB/s  ETA {rem:.0f}s")

    def done(self):
        self._bar['value'] = 100
        self._sv.set("✓ Completado")
        self.after(3000, self.destroy)

# ═════════════════════════════════════════════════════════════════════════════
#  APLICACIÓN PRINCIPAL
# ═════════════════════════════════════════════════════════════════════════════

class App:
    def __init__(self):
        self.root = Tk()
        self.root.title("🎬 Organizador de Películas v5.0")
        self.root.geometry("1020x700")
        self.root.minsize(820, 560)
        self.root.protocol("WM_DELETE_WINDOW", self._salir)
        aplicar_tema(self.root)

        # Config vars
        self.v_watch    = StringVar()
        self.v_dest     = StringVar()
        self.v_tmdb     = StringVar()
        self.v_omdb     = StringVar()
        self.v_lang     = StringVar(value="es")
        self.v_automode = BooleanVar(value=False)
        self.v_auto_carpeta = StringVar(value="Películas")
        self.v_notif    = BooleanVar(value=True)
        self.v_tray     = BooleanVar(value=False)

        # Estado
        self._obs       = None
        self._running   = False
        self._seen      = set()
        self._lock      = threading.Lock()
        self._movie_api = None
        self._omdb_key  = ''
        self._log_q     = queue.Queue()
        self._pending_q = queue.Queue()
        self._tray_icon = None

        self._load_cfg()
        if self.v_tmdb.get() and TMDB_AVAILABLE:
            self._init_tmdb()

        self._build_ui()
        self._setup_log()
        self._poll_log()
        self._poll_pending()

    # ═══════════════════════════════════════════════════════════════════════
    #  PIPELINE
    # ═══════════════════════════════════════════════════════════════════════

    def _poll_pending(self):
        try:
            while True:
                item = self._pending_q.get_nowait()
                self._abrir_dialogo(item)
        except queue.Empty: pass
        self.root.after(200, self._poll_pending)

    def _encolar(self, path):
        with self._lock:
            if path in self._seen: return
            self._seen.add(path)
        threading.Thread(target=self._worker_io, args=(path,), daemon=True).start()

    def _worker_io(self, path):
        try:
            if not os.path.exists(path):
                self._seen.discard(path); return

            folder, fn = os.path.split(path)
            _, ext     = os.path.splitext(fn)
            size       = os.path.getsize(path)
            self.logger.info(f"📁 {fn} ({fmt_size(size)})")

            if not is_stable(path):
                self.logger.info("⏳ En descarga, ignorando.")
                self._seen.discard(path); return

            # ¿Es serie?
            serie_info = detect_series(fn)
            if serie_info:
                self._procesar_serie(path, folder, fn, ext, size, serie_info)
                return

            # Es película
            reglas = cargar_reglas()
            title, year, purl, fuente = self._buscar(fn)
            if not title: title, year = clean_name(fn), ''

            # Modo automático
            if self.v_automode.get():
                dest = self.v_auto_carpeta.get() or "Películas"
                self.logger.info(f"⚡ Auto: {title} → {dest}")
                threading.Thread(target=self._mover,
                    args=(path,folder,fn,ext,title,year,dest,size,False),
                    daemon=True).start()
                return

            if title.lower() in reglas:
                dest = reglas[title.lower()]
                self.logger.info(f"📋 Regla: {title} → {dest}")
                threading.Thread(target=self._mover,
                    args=(path,folder,fn,ext,title,year,dest,size,False),
                    daemon=True).start()
            else:
                poster_img = self._get_poster(purl)
                self._pending_q.put({
                    'path':path,'folder':folder,'fn':fn,'ext':ext,
                    'title':title,'year':year,'fuente':fuente or '—',
                    'size':fmt_size(size),'size_bytes':size,
                    'poster_img':poster_img,'poster_url':purl,
                    'es_serie':False,
                })
        except Exception as e:
            self.logger.error(f"worker_io: {e}")
            self._seen.discard(path)

    def _procesar_serie(self, path, folder, fn, ext, size, serie_info):
        show, season, episode = serie_info
        dest_base = os.path.join(self.v_dest.get(), safe_fn(show),
                                 f"Temporada {season:02d}")
        os.makedirs(dest_base, exist_ok=True)
        new_name  = safe_fn(f"{show} S{season:02d}E{episode:02d}{ext}")
        dest_path = os.path.join(dest_base, new_name)
        i = 1
        while os.path.exists(dest_path):
            dest_path = os.path.join(dest_base,
                safe_fn(f"{show} S{season:02d}E{episode:02d} ({i}){ext}")); i+=1

        ev = threading.Event(); pw = [None]
        def _mk(): pw[0] = ProgBar(self._tf, fn); ev.set()
        self.root.after(0, _mk); ev.wait()
        def cb(d,t): self.root.after(0, pw[0].tick, d, t)

        ok = move_cb(path, dest_path, cb)
        if ok:
            self.root.after(0, pw[0].done)
            self.logger.info(f"📺 Serie: {show} S{season:02d}E{episode:02d}")
            registrar_movimiento(show, path, dest_path, size, es_serie=True)
            if self.v_notif.get():
                notificar("📺 Serie organizada",
                           f"{show} S{season:02d}E{episode:02d}")
            self.root.after(0, self._actualizar_cola_widget)
        else:
            self.root.after(0, pw[0].destroy)
            self.logger.error(f"❌ Serie: {fn}")
        self._seen.discard(path)

    def _abrir_dialogo(self, item):
        carpetas = self._carpetas()
        dlg = DestinoDialog(
            self.root, item['title'], item['year'], item['fn'],
            item['size'], item['fuente'], item['poster_img'],
            carpetas, self.v_dest.get(), self)
        dest = dlg.result
        if dest is None:
            self.logger.info("Cancelado.")
            self._seen.discard(item['path']); return

        if dest != "Pendientes":
            reglas = cargar_reglas()
            reglas[item['title'].lower()] = dest
            guardar_reglas(reglas); self._reload_rules()
            self.logger.info(f"💾 Regla: {item['title']} → {dest}")

        threading.Thread(target=self._mover,
            args=(item['path'],item['folder'],item['fn'],item['ext'],
                  item['title'],item['year'],dest,item['size_bytes'],False),
            daemon=True).start()

    def _mover(self, path, folder, fn, ext, title, year, dest, size, es_serie):
        try:
            dest_dir  = os.path.join(self.v_dest.get(), dest)
            os.makedirs(dest_dir, exist_ok=True)
            new_name  = safe_fn(f"{title} ({year}){ext}" if year else f"{title}{ext}")
            dest_path = os.path.join(dest_dir, new_name)
            stem, sfx = os.path.splitext(new_name); i = 1
            while os.path.exists(dest_path):
                dest_path = os.path.join(dest_dir, f"{stem} ({i}){sfx}"); i+=1

            ev = threading.Event(); pw = [None]
            def _mk(): pw[0] = ProgBar(self._tf, fn); ev.set()
            self.root.after(0, _mk); ev.wait()
            def cb(d,t): self.root.after(0, pw[0].tick, d, t)

            ok = move_cb(path, dest_path, cb)
            if ok:
                self.root.after(0, pw[0].done)
                self.logger.info(f"✅ {os.path.basename(dest_path)}")
                self.root.after(0, self.v_status.set, f"✅ {title}")
                registrar_movimiento(title, path, dest_path, size, es_serie)
                self._subtitulos(folder, fn, dest_dir, stem)
                if self.v_notif.get():
                    notificar("🎬 Película organizada", f"{title} → {dest}")
                self.root.after(0, self._actualizar_stats)
                self.root.after(0, self._reload_historial)
                self.root.after(0, self._actualizar_cola_widget)
            else:
                self.root.after(0, pw[0].destroy)
                self.logger.error(f"❌ {fn}")
        except Exception as e:
            self.logger.error(f"_mover: {e}")
        finally:
            self._seen.discard(path)

    def _subtitulos(self, src, orig, dst, stem):
        base = os.path.splitext(orig)[0]
        for f in os.listdir(src):
            if f.startswith(base) and f.lower().endswith(SUBS_EXT):
                try:
                    shutil.move(os.path.join(src,f),
                        os.path.join(dst, safe_fn(stem+os.path.splitext(f)[1])))
                    self.logger.info(f"📝 Sub: {f}")
                except: pass

    # ═══════════════════════════════════════════════════════════════════════
    #  BÚSQUEDA
    # ═══════════════════════════════════════════════════════════════════════

    def _buscar(self, fn):
        clean = clean_name(fn); year = get_year(fn)
        if self._movie_api:
            words = clean.split()
            qs = ([f"{clean} {year}"] if year else []) + [clean]
            for i in range(1, min(5, len(words))):
                s = ' '.join(words[:-i])
                if len(s)>3: qs.append(s)
            for q in qs:
                r = self._tmdb_q(q)
                if r:
                    self.logger.info(f"🎬 TMDB [{q}] → {r[0]} ({r[1]})")
                    return r[0], r[1], r[2], "TMDB"
        r = self._omdb_q(clean, year)
        if r:
            self.logger.info(f"🎬 OMDb → {r[0]} ({r[1]})")
            return r[0], r[1], r[2], "OMDb"
        self.logger.warning(f"⚠ Sin identificar: {clean}")
        return None, year, None, None

    def _tmdb_q(self, q):
        if not self._movie_api: return None
        try:
            res = self._movie_api.search(q)
            if not res: return None
            f  = res[0]
            t  = str(getattr(f,'title',None) or getattr(f,'original_title',None) or q)
            d  = str(getattr(f,'release_date','') or '')
            yr = d[:4] if len(d)>=4 else ''
            pp = getattr(f,'poster_path',None)
            pu = f"https://image.tmdb.org/t/p/w300{pp}" if pp else None
            return t, yr, pu
        except: return None

    def _omdb_q(self, title, year=''):
        if not self._omdb_key: return None
        try:
            p = urllib.parse.urlencode({'t':title,'y':year,'apikey':self._omdb_key})
            with urllib.request.urlopen(f"https://www.omdbapi.com/?{p}",timeout=5) as r:
                d = json.loads(r.read())
            if d.get('Response')=='True':
                po = d.get('Poster','')
                return d['Title'], d.get('Year','')[:4], (po if po!='N/A' else None)
        except: pass
        return None

    def _get_poster(self, url):
        if not url or not PIL_AVAILABLE: return None
        try:
            with urllib.request.urlopen(url, timeout=6) as r: data = r.read()
            img = Image.open(io.BytesIO(data)).resize((110,165), Image.LANCZOS)
            return ImageTk.PhotoImage(img)
        except: return None

    def _init_tmdb(self):
        if not TMDB_AVAILABLE: return False
        try:
            t = TMDb(); t.api_key=self.v_tmdb.get()
            t.language=self.v_lang.get(); t.debug=False
            self._movie_api = TMDbMovie(); return True
        except: return False

    def _test_tmdb(self):
        if not self.v_tmdb.get():
            messagebox.showwarning("Aviso","Introduce la API Key."); return
        if self._init_tmdb():
            try:
                r = self._movie_api.search("avatar")
                messagebox.showinfo("TMDB","✅ OK" if r else "Key válida, sin resultados.")
            except Exception as e: messagebox.showerror("Error",str(e))

    # ═══════════════════════════════════════════════════════════════════════
    #  RENOMBRADO MASIVO
    # ═══════════════════════════════════════════════════════════════════════

    def _renombrado_masivo(self):
        carpeta = filedialog.askdirectory(title="Selecciona carpeta a renombrar")
        if not carpeta: return
        archivos = [f for f in os.listdir(carpeta)
                    if os.path.isfile(os.path.join(carpeta,f))
                    and f.lower().endswith(VIDEO_EXT)]
        if not archivos:
            messagebox.showinfo("Info","No hay vídeos en esa carpeta."); return

        # Preview en ventana
        prev = Toplevel(self.root)
        prev.withdraw()
        prev.title("Renombrado masivo — Preview")
        prev.geometry("820x500")
        prev.configure(bg=D["bg"])

        ttk.Label(prev, text=f"Se renombrarán {len(archivos)} archivo(s):",
                  font=("Segoe UI",10,"bold")).pack(padx=12, pady=8, anchor=W)

        cols = ('original','nuevo')
        tree = ttk.Treeview(prev, columns=cols, show='headings', height=18)
        tree.heading('original', text='Nombre original')
        tree.heading('nuevo',    text='Nombre nuevo (estimado)')
        tree.column('original', width=390, stretch=True)
        tree.column('nuevo',    width=390, stretch=True)
        sb = ttk.Scrollbar(prev, orient=VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side=RIGHT, fill=Y, padx=(0,8))
        tree.pack(fill=BOTH, expand=True, padx=12)

        mapa = {}
        for fn in archivos:
            _, ext = os.path.splitext(fn)
            nuevo = safe_fn(clean_name(fn)) + ext
            mapa[fn] = nuevo
            tree.insert('', END, values=(fn, nuevo))

        bf = ttk.Frame(prev); bf.pack(fill=X, padx=12, pady=8)
        def confirmar():
            n = 0
            for orig, nuevo in mapa.items():
                try:
                    src = os.path.join(carpeta, orig)
                    dst = os.path.join(carpeta, nuevo)
                    if src != dst and not os.path.exists(dst):
                        os.rename(src, dst); n+=1
                except Exception as e:
                    self.logger.error(f"Renombrado: {e}")
            prev.destroy()
            messagebox.showinfo("Listo", f"{n} archivo(s) renombrado(s).")

        ttk.Button(bf, text="✓ Confirmar renombrado",
                   command=confirmar).pack(side=LEFT, padx=(0,8))
        ttk.Button(bf, text="✕ Cancelar",
                   command=prev.destroy).pack(side=LEFT)

        prev.update_idletasks()
        prev.wm_attributes("-alpha", 0.0)
        prev.deiconify(); prev.update()
        prev.wm_attributes("-alpha", 1.0)

    # ═══════════════════════════════════════════════════════════════════════
    #  GALERÍA
    # ═══════════════════════════════════════════════════════════════════════

    def _abrir_galeria(self):
        dest = self.v_dest.get()
        if not dest or not os.path.exists(dest):
            messagebox.showwarning("Aviso","Configura la carpeta destino."); return

        gal = Toplevel(self.root)
        gal.withdraw()
        gal.title("Galería de carpetas")
        gal.geometry("900x600")
        gal.configure(bg=D["bg"])

        ttk.Label(gal, text="Galería de carpetas",
                  font=("Segoe UI",12,"bold")).pack(padx=12, pady=8, anchor=W)

        canvas = Canvas(gal, highlightthickness=0, bg=D["bg"])
        vsb = ttk.Scrollbar(gal, orient=VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side=RIGHT, fill=Y)
        canvas.pack(fill=BOTH, expand=True, padx=8)

        inner = Frame(canvas, bg=D["bg"])
        canvas.create_window((0,0), window=inner, anchor=NW)
        inner.bind("<Configure>",
                   lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

        carpetas = self._carpetas()
        stats    = cargar_stats()

        col, MAX_COL = 0, 4
        for nombre in carpetas:
            count = stats.get('carpetas',{}).get(nombre, 0)
            cell  = Frame(inner, bg=D["surface"],
                          highlightthickness=1,
                          highlightbackground=D["sep"],
                          padx=10, pady=10)
            cell.grid(row=col//MAX_COL, column=col%MAX_COL,
                      padx=8, pady=8, sticky=N)

            thumb = self._thumb_carpeta(os.path.join(dest, nombre))
            if thumb:
                lbl = Label(cell, image=thumb, bg=D["surface"])
                lbl._img = thumb; lbl.pack()
            else:
                Label(cell, text="🎬", font=(_FONT, 28),
                      bg=D["surface"], fg=D["accent"]).pack()

            Label(cell, text=nombre[:20], font=_f(9, "bold"),
                  bg=D["surface"], fg=D["text"], wraplength=120).pack(pady=(4,0))
            Label(cell, text=f"{count} archivos",
                  font=_f(8), bg=D["surface"], fg=D["text3"]).pack()
            col += 1

        gal.update_idletasks()
        gal.wm_attributes("-alpha", 0.0)
        gal.deiconify(); gal.update()
        gal.wm_attributes("-alpha", 1.0)

    def _thumb_carpeta(self, carpeta_path):
        """Intenta cargar el póster de la primera película de una carpeta."""
        if not PIL_AVAILABLE: return None
        try:
            for f in os.listdir(carpeta_path):
                fp = os.path.join(carpeta_path, f)
                if os.path.isfile(fp) and f.lower().endswith(('.jpg','.jpeg','.png')):
                    img = Image.open(fp).resize((100,140), Image.LANCZOS)
                    return ImageTk.PhotoImage(img)
        except: pass
        return None

    # ═══════════════════════════════════════════════════════════════════════
    #  BANDEJA DEL SISTEMA
    # ═══════════════════════════════════════════════════════════════════════

    def _minimizar_bandeja(self):
        if not TRAY:
            # Sin pystray: solo minimizar a barra de tareas
            self.root.withdraw()
            messagebox.showinfo(
                "Minimizado",
                "La app sigue corriendo. Cierra desde el menú Archivo → Salir.",
                parent=None)
            return

        self.root.withdraw()
        img = PilImage.new('RGB', (64,64), color=(30,30,30))
        menu = pystray.Menu(
            pystray.MenuItem("Mostrar", self._mostrar_desde_bandeja),
            pystray.MenuItem("Salir",   self._salir_bandeja),
        )
        self._tray_icon = pystray.Icon("organizador", img,
                                        "Organizador Películas", menu)
        threading.Thread(target=self._tray_icon.run, daemon=True).start()

    def _mostrar_desde_bandeja(self):
        if self._tray_icon: self._tray_icon.stop(); self._tray_icon = None
        self.root.after(0, self.root.deiconify)

    def _salir_bandeja(self):
        if self._tray_icon: self._tray_icon.stop(); self._tray_icon = None
        self.root.after(0, self._salir)

    # ═══════════════════════════════════════════════════════════════════════
    #  UI
    # ═══════════════════════════════════════════════════════════════════════

    def _build_ui(self):
        self._build_menu()
        nb = ttk.Notebook(self.root)
        nb.pack(fill=BOTH, expand=True, padx=6, pady=6)

        tabs = [("  Principal  ", self._tab_main),
                ("  Configuración  ", self._tab_cfg),
                ("  Reglas  ", self._tab_rules),
                ("  Historial  ", self._tab_historial),
                ("  Estadísticas  ", self._tab_stats),
                ("  Ayuda  ", self._tab_help)]

        for nombre, builder in tabs:
            t = ttk.Frame(nb); nb.add(t, text=nombre); builder(t)

        bar = ttk.Frame(self.root, relief=SUNKEN)
        bar.pack(fill=X, side=BOTTOM)
        self.v_status = StringVar(value="Listo")
        ttk.Label(bar, textvariable=self.v_status, anchor=W).pack(
            fill=X, padx=8, pady=2)

        # Aplicar tema oscuro a todos los widgets tk estándar
        tematizar_tk(self.root)

    def _build_menu(self):
        m = Menu(self.root, tearoff=0); self.root.config(menu=m)
        fm = Menu(m, tearoff=0); m.add_cascade(label="Archivo", menu=fm)
        fm.add_command(label="Guardar configuración", command=self._save_cfg)
        fm.add_separator()
        fm.add_command(label="Minimizar a bandeja", command=self._minimizar_bandeja)
        fm.add_separator()
        fm.add_command(label="Salir", command=self._salir)

        tm = Menu(m, tearoff=0); m.add_cascade(label="Herramientas", menu=tm)
        tm.add_command(label="Procesar existentes", command=self._proc_existentes)
        tm.add_command(label="Renombrado masivo",   command=self._renombrado_masivo)
        tm.add_command(label="Galería de carpetas", command=self._abrir_galeria)
        tm.add_command(label="Limpiar carpetas vacías", command=self._limpiar)
        tm.add_separator()
        tm.add_command(label="Exportar reglas", command=self._export_rules)
        tm.add_command(label="Importar reglas", command=self._import_rules)
        tm.add_separator()
        tm.add_command(label="Deshacer último movimiento", command=self._deshacer)

        vm = Menu(m, tearoff=0); m.add_cascade(label="Ver", menu=vm)
        vm.add_command(label="Limpiar log",
                       command=lambda: self._logtxt.delete(1.0,END))
        vm.add_command(label="Abrir descargas",
                       command=lambda: self._open(self.v_watch.get()))
        vm.add_command(label="Abrir destino",
                       command=lambda: self._open(self.v_dest.get()))

    def _tab_main(self, p):
        # Botones control
        cf = ttk.LabelFrame(p, text="Control"); cf.pack(fill=X, padx=10, pady=6)
        bf = ttk.Frame(cf); bf.pack(pady=6)
        self._btn_start = ttk.Button(bf, text="▶ INICIAR",
                                      command=self._start, width=16)
        self._btn_start.pack(side=LEFT, padx=4)
        self._btn_stop  = ttk.Button(bf, text="⏹ DETENER",
                                      command=self._stop, width=14, state=DISABLED)
        self._btn_stop.pack(side=LEFT, padx=4)
        ttk.Button(bf, text="↺ Procesar existentes",
                   command=self._proc_existentes, width=22).pack(side=LEFT, padx=4)
        ttk.Button(bf, text="🖼 Galería",
                   command=self._abrir_galeria, width=12).pack(side=LEFT, padx=4)
        ttk.Button(bf, text="↩ Deshacer",
                   command=self._deshacer, width=12).pack(side=LEFT, padx=4)

        # Estado
        ef = ttk.LabelFrame(p, text="Estado"); ef.pack(fill=X, padx=10, pady=4)
        self.v_estado = StringVar(value="⏸ Detenido")
        ttk.Label(ef, textvariable=self.v_estado,
                  font=("Segoe UI",10)).pack(anchor=W, padx=8, pady=4)

        # Cola pendiente
        qf = ttk.LabelFrame(p, text="Cola de archivos pendientes")
        qf.pack(fill=X, padx=10, pady=4)
        self._cola_lbl = ttk.Label(qf, text="Sin archivos pendientes",
                                    font=("Segoe UI",9))
        self._cola_lbl.pack(anchor=W, padx=8, pady=4)

        # Transferencias
        self._tf = ttk.LabelFrame(p, text="Transferencias en curso")
        self._tf.pack(fill=X, padx=10, pady=4)

        # Log
        lf = ttk.LabelFrame(p, text="Log"); lf.pack(fill=BOTH, expand=True, padx=10, pady=4)
        self._logtxt = Text(lf, height=10, font=("Consolas",9), wrap=WORD,
                            bg=D["entry"], fg=D["text"],
                            insertbackground=D["accent"],
                            selectbackground=D["sel"],
                            relief='flat',
                            highlightthickness=1,
                            highlightbackground=D["border"])
        sb2 = ttk.Scrollbar(lf, command=self._logtxt.yview)
        self._logtxt.configure(yscrollcommand=sb2.set)
        sb2.pack(side=RIGHT, fill=Y)
        self._logtxt.pack(fill=BOTH, expand=True, padx=4, pady=4)
        self._logtxt.tag_config("W", foreground=D["orange"])
        self._logtxt.tag_config("E", foreground=D["red"])
        ttk.Button(lf, text="Limpiar",
                   command=lambda: self._logtxt.delete(1.0,END)).pack(
            anchor=E, padx=4, pady=2)

    def _tab_cfg(self, p):
        canvas = Canvas(p, highlightthickness=0)
        vsb = ttk.Scrollbar(p, orient=VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side=RIGHT, fill=Y); canvas.pack(fill=BOTH, expand=True)
        f = Frame(canvas); canvas.create_window((0,0), window=f, anchor=NW)
        f.bind("<Configure>",
               lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

        row = [0]
        def hdr(txt):
            ttk.Separator(f).grid(row=row[0], column=0, columnspan=3,
                                   sticky=EW, padx=20, pady=6); row[0]+=1
            ttk.Label(f, text=txt, font=("Segoe UI",10,"bold")).grid(
                row=row[0], column=0, columnspan=3, sticky=W, padx=20, pady=4); row[0]+=1

        def fld(lbl, var, secret=False, note=''):
            ttk.Label(f, text=lbl).grid(row=row[0], column=0,
                                         sticky=W, padx=20, pady=3)
            ttk.Entry(f, textvariable=var, width=44,
                      show="*" if secret else "").grid(
                row=row[0], column=1, padx=6, sticky=EW)
            if note:
                ttk.Label(f, text=note, foreground="gray").grid(
                    row=row[0], column=2, sticky=W, padx=4)
            row[0]+=1

        def folder_fld(lbl, var):
            ttk.Label(f, text=lbl).grid(row=row[0], column=0,
                                         sticky=W, padx=20, pady=3)
            ttk.Entry(f, textvariable=var, width=44).grid(
                row=row[0], column=1, padx=6, sticky=EW)
            ttk.Button(f, text="Explorar",
                       command=lambda v=var: v.set(
                           filedialog.askdirectory() or v.get())
                       ).grid(row=row[0], column=2, padx=4); row[0]+=1

        hdr("CARPETAS")
        folder_fld("Descargas:", self.v_watch)
        folder_fld("Destino:",   self.v_dest)

        hdr("TMDB")
        ttk.Label(f, text="API Key TMDB:").grid(row=row[0], column=0,
                                                  sticky=W, padx=20, pady=3)
        ttk.Entry(f, textvariable=self.v_tmdb, width=44, show="*").grid(
            row=row[0], column=1, padx=6, sticky=EW)
        ttk.Button(f, text="Probar",
                   command=self._test_tmdb).grid(row=row[0], column=2, padx=4)
        row[0]+=1
        ttk.Label(f, text="Idioma:").grid(row=row[0], column=0,
                                           sticky=W, padx=20, pady=3)
        ttk.Combobox(f, textvariable=self.v_lang,
                     values=['es','en','fr','de','it','pt'],
                     width=8, state='readonly').grid(
            row=row[0], column=1, sticky=W, padx=6); row[0]+=1

        hdr("OMDB (fallback)")
        fld("API Key OMDb:", self.v_omdb, secret=True, note="omdbapi.com — gratis")

        hdr("COMPORTAMIENTO")
        # Modo automático
        ttk.Checkbutton(f, text="Modo automático (mover sin preguntar)",
                        variable=self.v_automode).grid(
            row=row[0], column=0, columnspan=2, sticky=W, padx=20, pady=3); row[0]+=1
        ttk.Label(f, text="Carpeta automática:").grid(
            row=row[0], column=0, sticky=W, padx=20, pady=3)
        ttk.Entry(f, textvariable=self.v_auto_carpeta, width=28).grid(
            row=row[0], column=1, sticky=W, padx=6); row[0]+=1

        # Notificaciones
        ttk.Checkbutton(f, text="Notificaciones de Windows",
                        variable=self.v_notif).grid(
            row=row[0], column=0, columnspan=2, sticky=W, padx=20, pady=3); row[0]+=1

        ttk.Separator(f).grid(row=row[0], column=0, columnspan=3,
                               sticky=EW, padx=20, pady=10); row[0]+=1
        ttk.Button(f, text="💾  Guardar configuración",
                   command=self._save_cfg, width=28).grid(
            row=row[0], column=0, columnspan=3, pady=8); row[0]+=1

        f.columnconfigure(1, weight=1)

    def _tab_rules(self, p):
        tb = ttk.Frame(p); tb.pack(fill=X, padx=10, pady=8)
        ttk.Label(tb, text="Reglas guardadas",
                  font=("Segoe UI",11,"bold")).pack(side=LEFT)
        for txt, cmd in [("↺",self._reload_rules),("✏",self._edit_rule),
                          ("🗑",self._del_rule),("↑",self._export_rules),
                          ("↓",self._import_rules)]:
            ttk.Button(tb, text=txt, command=cmd, width=4).pack(side=RIGHT, padx=2)

        tf = ttk.Frame(p); tf.pack(fill=BOTH, expand=True, padx=10, pady=(0,10))
        self._tree = ttk.Treeview(tf, columns=('peli','carpeta'), show='headings')
        self._tree.heading('peli',    text='Título detectado')
        self._tree.heading('carpeta', text='Carpeta destino')
        self._tree.column('peli',    width=420, stretch=True)
        self._tree.column('carpeta', width=200, stretch=True)
        vs = ttk.Scrollbar(tf, orient=VERTICAL, command=self._tree.yview)
        self._tree.configure(yscrollcommand=vs.set)
        vs.pack(side=RIGHT, fill=Y); self._tree.pack(fill=BOTH, expand=True)
        self._reload_rules()

    def _tab_historial(self, p):
        tb = ttk.Frame(p); tb.pack(fill=X, padx=10, pady=8)
        ttk.Label(tb, text="Historial de movimientos",
                  font=("Segoe UI",11,"bold")).pack(side=LEFT)
        ttk.Button(tb, text="↩ Deshacer último",
                   command=self._deshacer).pack(side=RIGHT, padx=4)
        ttk.Button(tb, text="↺ Recargar",
                   command=self._reload_historial).pack(side=RIGHT, padx=4)

        tf = ttk.Frame(p); tf.pack(fill=BOTH, expand=True, padx=10, pady=(0,10))
        cols = ('fecha','titulo','destino','tamaño','tipo')
        self._hist_tree = ttk.Treeview(tf, columns=cols, show='headings')
        for col, lbl, w in [('fecha','Fecha',130),('titulo','Título',260),
                              ('destino','Destino',200),
                              ('tamaño','Tamaño',80),('tipo','Tipo',60)]:
            self._hist_tree.heading(col, text=lbl)
            self._hist_tree.column(col, width=w, stretch=(col=='titulo'))
        vs = ttk.Scrollbar(tf, orient=VERTICAL, command=self._hist_tree.yview)
        self._hist_tree.configure(yscrollcommand=vs.set)
        vs.pack(side=RIGHT, fill=Y); self._hist_tree.pack(fill=BOTH, expand=True)
        self._reload_historial()

    def _tab_stats(self, p):
        f = ttk.Frame(p); f.pack(fill=BOTH, expand=True, padx=20, pady=16)
        ttk.Label(f, text="Estadísticas",
                  font=("Segoe UI",13,"bold")).pack(anchor=W, pady=(0,12))

        self._stats_frame = ttk.Frame(f)
        self._stats_frame.pack(fill=BOTH, expand=True)
        self._actualizar_stats()

    def _tab_help(self, p):
        f = ttk.Frame(p); f.pack(fill=BOTH, expand=True, padx=20, pady=16)
        t = Text(f, font=("Segoe UI",10), wrap=WORD, relief=FLAT,
                 bg=D["surface"], fg=D["text"],
                 insertbackground=D["accent"],
                 selectbackground=D["sel"],
                 highlightthickness=0)
        t.pack(fill=BOTH, expand=True)
        t.insert(END, (
            "ORGANIZADOR DE PELÍCULAS v5.0 — Guía rápida\n\n"
            "CONFIGURACIÓN\n"
            "1. Carpeta de descargas: donde caen los vídeos.\n"
            "2. Carpeta destino: donde se organizan.\n"
            "3. API Key TMDB (gratis en themoviedb.org).\n"
            "4. API Key OMDb (gratis en omdbapi.com) — fallback.\n"
            "5. Guarda la configuración.\n\n"
            "FUNCIONAMIENTO\n"
            "• INICIAR → monitorea la carpeta de descargas.\n"
            "• Al detectar un vídeo: busca en TMDB/OMDb, muestra el diálogo.\n"
            "• Si hay regla guardada → se mueve sin preguntar.\n"
            "• Modo automático → mueve siempre a la carpeta configurada.\n\n"
            "SERIES\n"
            "• Detecta automáticamente formato S01E03.\n"
            "• Crea subcarpeta por serie y temporada.\n"
            "• No necesita confirmación.\n\n"
            "HISTORIAL Y DESHACER\n"
            "• Cada movimiento queda registrado en la pestaña Historial.\n"
            "• 'Deshacer último' mueve el archivo de vuelta al origen.\n\n"
            "GALERÍA\n"
            "• Muestra tus carpetas de destino con estadísticas.\n"
            "• Si hay pósters (.jpg/.png) en las carpetas, los muestra.\n\n"
            "RENOMBRADO MASIVO\n"
            "• Herramientas → Renombrado masivo.\n"
            "• Preview antes de confirmar.\n\n"
            "BANDEJA DEL SISTEMA\n"
            "• Archivo → Minimizar a bandeja (requiere pystray).\n"
            "• Sigue monitoreando en segundo plano.\n\n"
            f"v5.0 — {datetime.now().strftime('%d/%m/%Y')}\n"
        ))
        t.config(state=DISABLED)

    # ═══════════════════════════════════════════════════════════════════════
    #  HISTORIAL / STATS / COLA
    # ═══════════════════════════════════════════════════════════════════════

    def _reload_historial(self):
        if not hasattr(self, '_hist_tree'): return
        for r in self._hist_tree.get_children(): self._hist_tree.delete(r)
        for h in cargar_historial():
            fecha = h.get('fecha','')[:16].replace('T',' ')
            size  = fmt_size(h.get('size',0))
            tipo  = "📺 Serie" if h.get('serie') else "🎬 Película"
            dest  = os.path.basename(os.path.dirname(h.get('dst','')))
            self._hist_tree.insert('', END,
                values=(fecha, h.get('titulo',''), dest, size, tipo))

    def _actualizar_stats(self):
        if not hasattr(self, '_stats_frame'): return
        for w in self._stats_frame.winfo_children(): w.destroy()
        s = cargar_stats()

        datos = [
            ("🎬 Películas organizadas", str(s.get('total_peliculas',0))),
            ("📺 Episodios organizados", str(s.get('total_series',0))),
            ("💾 Total movido",          fmt_size(s.get('bytes_movidos',0))),
        ]
        carpetas = s.get('carpetas',{})
        if carpetas:
            top = max(carpetas, key=carpetas.get)
            datos.append(("📁 Carpeta más activa", f"{top} ({carpetas[top]})"))

        for i, (lbl, val) in enumerate(datos):
            card = ttk.LabelFrame(self._stats_frame, text=lbl)
            card.grid(row=i//2, column=i%2, padx=12, pady=8, sticky=EW)
            ttk.Label(card, text=val, font=("Segoe UI",18,"bold")).pack(
                padx=20, pady=12)

        self._stats_frame.columnconfigure(0, weight=1)
        self._stats_frame.columnconfigure(1, weight=1)

        # Tabla top carpetas
        if carpetas:
            ttk.Label(self._stats_frame, text="Top carpetas:",
                      font=("Segoe UI",10,"bold")).grid(
                row=3, column=0, columnspan=2, sticky=W, padx=12, pady=(8,2))
            for i, (c, n) in enumerate(
                    sorted(carpetas.items(), key=lambda x:-x[1])[:8]):
                ttk.Label(self._stats_frame,
                          text=f"  {c}: {n} archivo(s)").grid(
                    row=4+i, column=0, columnspan=2, sticky=W, padx=20)

    def _actualizar_cola_widget(self):
        n = self._pending_q.qsize()
        if n == 0:
            self._cola_lbl.config(text="Sin archivos pendientes")
        else:
            self._cola_lbl.config(text=f"⏳ {n} archivo(s) esperando diálogo")

    # ═══════════════════════════════════════════════════════════════════════
    #  ACCIONES
    # ═══════════════════════════════════════════════════════════════════════

    def _deshacer(self):
        ultimo, err = deshacer_ultimo()
        if err:
            messagebox.showwarning("Deshacer", err); return
        self.logger.info(f"↩ Deshecho: {ultimo['titulo']}")
        self._reload_historial(); self._actualizar_stats()
        messagebox.showinfo("Deshecho",
            f"'{ultimo['titulo']}' vuelto a su ubicación original.")

    def _start(self):
        wf = self.v_watch.get()
        if not wf or not self.v_dest.get():
            messagebox.showwarning("Aviso","Configura las carpetas."); return
        if not os.path.exists(wf):
            messagebox.showerror("Error","La carpeta no existe."); return
        if self._running: return
        self._running = True
        threading.Thread(target=self._run_obs, daemon=True).start()
        self._btn_start.config(state=DISABLED)
        self._btn_stop.config(state=NORMAL)
        self.v_estado.set(f"🟢 Monitoreando: {wf}")
        self.logger.info(f"▶ Iniciado: {wf}")

    def _stop(self):
        self._running = False
        if self._obs: self._obs.stop()
        self._btn_start.config(state=NORMAL)
        self._btn_stop.config(state=DISABLED)
        self.v_estado.set("⏸ Detenido")
        self.logger.info("⏹ Detenido.")

    def _run_obs(self):
        h = WH(self); self._obs = Observer()
        self._obs.schedule(h, self.v_watch.get(), recursive=False)
        self._obs.start()
        while self._running: time.sleep(1)
        self._obs.stop(); self._obs.join()

    def _proc_existentes(self):
        wf = self.v_watch.get()
        if not wf or not os.path.exists(wf):
            messagebox.showwarning("Aviso","Carpeta no válida."); return
        files = [f for f in os.listdir(wf)
                 if os.path.isfile(os.path.join(wf,f))
                 and f.lower().endswith(VIDEO_EXT)]
        if not files: messagebox.showinfo("Info","Sin vídeos."); return
        if messagebox.askyesno("Confirmar",
                                f"{len(files)} archivo(s). ¿Procesar?"):
            for f in files: self._encolar(os.path.join(wf, f))

    # ═══════════════════════════════════════════════════════════════════════
    #  REGLAS
    # ═══════════════════════════════════════════════════════════════════════

    def _reload_rules(self):
        if not hasattr(self,'_tree'): return
        for r in self._tree.get_children(): self._tree.delete(r)
        for p,c in sorted(cargar_reglas().items()):
            self._tree.insert('', END, values=(p,c))

    def _edit_rule(self):
        sel = self._tree.selection()
        if not sel: return
        p, a = self._tree.item(sel[0],'values')
        n = simpledialog.askstring("Editar",f"Nueva carpeta para «{p}»:",initialvalue=a)
        if n:
            r = cargar_reglas(); r[p] = n.strip()
            guardar_reglas(r); self._reload_rules()

    def _del_rule(self):
        sel = self._tree.selection()
        if not sel: return
        if messagebox.askyesno("Confirmar","¿Eliminar?"):
            r = cargar_reglas()
            for it in sel: r.pop(self._tree.item(it,'values')[0], None)
            guardar_reglas(r); self._reload_rules()

    def _export_rules(self):
        dst = filedialog.asksaveasfilename(defaultextension=".json",
                                            filetypes=[("JSON","*.json")])
        if dst and os.path.exists(RULES_FILE):
            shutil.copy(RULES_FILE, dst); messagebox.showinfo("OK","Exportado.")

    def _import_rules(self):
        src = filedialog.askopenfilename(filetypes=[("JSON","*.json")])
        if src: shutil.copy(src, RULES_FILE); self._reload_rules()

    # ═══════════════════════════════════════════════════════════════════════
    #  CONFIGURACIÓN
    # ═══════════════════════════════════════════════════════════════════════

    def _load_cfg(self):
        c = cargar_json(CONFIG_FILE, {})
        self.v_watch.set(c.get('watch',''))
        self.v_dest.set(c.get('dest',''))
        self.v_tmdb.set(c.get('tmdb',''))
        self.v_omdb.set(c.get('omdb',''))
        self.v_lang.set(c.get('lang','es'))
        self.v_automode.set(c.get('automode', False))
        self.v_auto_carpeta.set(c.get('auto_carpeta','Películas'))
        self.v_notif.set(c.get('notif', True))
        self._omdb_key = c.get('omdb','')

    def _save_cfg(self):
        if not self.v_watch.get() or not self.v_dest.get():
            messagebox.showwarning("Aviso","Configura las dos carpetas."); return
        guardar_json(CONFIG_FILE, {
            'watch': self.v_watch.get(), 'dest': self.v_dest.get(),
            'tmdb':  self.v_tmdb.get(),  'omdb': self.v_omdb.get(),
            'lang':  self.v_lang.get(),
            'automode': self.v_automode.get(),
            'auto_carpeta': self.v_auto_carpeta.get(),
            'notif': self.v_notif.get(),
        })
        self._omdb_key = self.v_omdb.get()
        if self.v_tmdb.get(): self._init_tmdb()
        self.logger.info("💾 Config guardada.")
        messagebox.showinfo("OK","Configuración guardada.")

    # ═══════════════════════════════════════════════════════════════════════
    #  MISC
    # ═══════════════════════════════════════════════════════════════════════

    def _carpetas(self):
        d = self.v_dest.get()
        if not d or not os.path.exists(d): return []
        return sorted(x for x in os.listdir(d)
                      if os.path.isdir(os.path.join(d,x)) and not x.startswith('.'))

    def _open(self, p):
        if p and os.path.exists(p):
            try: os.startfile(p)
            except: subprocess.Popen(['xdg-open',p])

    def _limpiar(self):
        d = self.v_dest.get()
        if not d: return
        if messagebox.askyesno("Confirmar","¿Eliminar carpetas vacías?"):
            n = 0
            for rt, dirs, _ in os.walk(d, topdown=False):
                for x in dirs:
                    pp = os.path.join(rt,x)
                    if not os.listdir(pp): os.rmdir(pp); n+=1
            messagebox.showinfo("OK", f"{n} eliminada(s).")

    def _salir(self):
        if self._running: self._stop()
        self.root.quit(); self.root.destroy()

    # ═══════════════════════════════════════════════════════════════════════
    #  LOGGING
    # ═══════════════════════════════════════════════════════════════════════

    def _setup_log(self):
        fmt = logging.Formatter('%(asctime)s %(levelname)-8s %(message)s','%H:%M:%S')
        qh = QH(self._log_q); qh.setFormatter(fmt)
        fh = logging.FileHandler(LOG_FILE, encoding='utf-8'); fh.setFormatter(fmt)
        rl = logging.getLogger(); rl.setLevel(logging.INFO)
        rl.addHandler(qh); rl.addHandler(fh)
        self.logger = logging.getLogger(__name__)

    def _poll_log(self):
        try:
            while True:
                msg = self._log_q.get_nowait()
                tag = "E" if "ERROR" in msg else "W" if "WARNING" in msg else ""
                self._logtxt.insert(END, msg+'\n', tag)
                self._logtxt.see(END)
        except queue.Empty: pass
        self.root.after(100, self._poll_log)

    def run(self): self.root.mainloop()

# ═════════════════════════════════════════════════════════════════════════════
#  WATCHDOG
# ═════════════════════════════════════════════════════════════════════════════

class WH(FileSystemEventHandler):
    def __init__(self, app): super().__init__(); self.app = app
    def on_created(self, e):
        if not e.is_directory: self._ck(e.src_path)
    def on_modified(self, e):
        if not e.is_directory: self._ck(e.src_path)
    def _ck(self, p):
        if p.endswith('.!ut'): return
        if p.lower().endswith(VIDEO_EXT):
            time.sleep(2); self.app._encolar(p)

# ═════════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    App().run()
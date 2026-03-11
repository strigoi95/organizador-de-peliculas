#!/usr/bin/env python3
"""Verifica qué dependencias tienes instaladas para el Organizador de Películas."""

paquetes = [
    ("Pillow",      "PIL",         "Pósters en el diálogo y galería visual"),
    ("plyer",       "plyer",       "Notificaciones de Windows"),
    ("win10toast",  "win10toast",  "Notificaciones de Windows (alternativa)"),
    ("pystray",     "pystray",     "Minimizar a bandeja del sistema"),
    ("watchdog",    "watchdog",    "⚠ REQUERIDO — Monitorear carpeta"),
    ("tmdbv3api",   "tmdbv3api",   "⚠ REQUERIDO — Buscar películas en TMDB"),
]

print("\n" + "="*60)
print("  VERIFICACIÓN DE DEPENDENCIAS")
print("="*60)

falta = []
for nombre, modulo, descripcion in paquetes:
    try:
        __import__(modulo)
        estado = "✅ instalado"
    except ImportError:
        estado = "❌ NO instalado"
        falta.append(nombre)
    print(f"  {estado:<20} {nombre:<14} {descripcion}")

print("="*60)

if falta:
    print("\nPara instalar lo que falta, ejecuta:")
    print(f"\n  pip install {' '.join(falta)}\n")
else:
    print("\n¡Todo instalado! La app funcionará al 100%.\n")

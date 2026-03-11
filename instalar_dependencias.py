#!/usr/bin/env python3
"""Instala todas las dependencias opcionales del Organizador de Películas."""
import subprocess, sys

paquetes = [
    ("Pillow",     "Pósters y galería visual"),
    ("plyer",      "Notificaciones de Windows"),
    ("pystray",    "Minimizar a bandeja del sistema"),
]

print("\n" + "="*55)
print("  INSTALANDO DEPENDENCIAS")
print("="*55)

errores = []
for pkg, desc in paquetes:
    print(f"\n▶ Instalando {pkg} ({desc})...")
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", pkg],
        capture_output=True, text=True
    )
    if result.returncode == 0:
        print(f"  ✅ {pkg} instalado correctamente.")
    else:
        print(f"  ❌ Error instalando {pkg}:")
        print(f"     {result.stderr.strip()[:200]}")
        errores.append(pkg)

print("\n" + "="*55)
if not errores:
    print("  ✅ Todo instalado. Ya puedes usar la app al 100%.")
else:
    print(f"  ⚠ Fallaron: {', '.join(errores)}")
    print("  Intenta manualmente: pip install " + " ".join(errores))
print("="*55 + "\n")

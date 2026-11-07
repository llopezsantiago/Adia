"""
Script de verificación de diseño responsivo y adaptabilidad fluida de vistas
"""
import sys
import os

# Asegurar path de importación
sys.path.insert(0, os.path.abspath("."))

import flet as ft
from src.views.auth_view import crear_vista_auth
from src.views.app_lock_view import crear_vista_app_lock

def test_instanciar_vistas():
    print("Probando instanciación de vistas responsivas...")
    
    # Crear un mock de page básico
    class MockPage:
        def __init__(self, width=360, height=800):
            self.width = width
            self.height = height
            self.controls = []
            self.overlay = []
            self.platform = ft.PagePlatform.ANDROID
        def update(self):
            pass
        def add(self, *c):
            self.controls.extend(c)

    viewports = [320, 360, 384, 392, 412, 600, 768, 1080]
    for w in viewports:
        page = MockPage(width=w)
        vista_auth = crear_vista_auth(page)
        assert vista_auth is not None
        assert isinstance(vista_auth, ft.Container)
        assert vista_auth.expand is True
        
        # Verificar que fila_responsiva está en la vista
        lv = vista_auth.content
        assert isinstance(lv, ft.ListView)
        fila = lv.controls[0]
        assert isinstance(fila, ft.ResponsiveRow)
        col_container = fila.controls[0]
        assert col_container.col == {"xs": 12, "sm": 10, "md": 8, "lg": 6, "xl": 4}
        
        vista_lock = crear_vista_app_lock(page)
        assert vista_lock is not None
        assert isinstance(vista_lock, ft.Container)
        assert vista_lock.expand is True
        lv_lock = vista_lock.content
        assert isinstance(lv_lock, ft.ListView)
        fila_lock = lv_lock.controls[0]
        assert isinstance(fila_lock, ft.ResponsiveRow)
        
        print(f"  ✓ Viewport {w}dp: AuthView y AppLockView instanciadas con ResponsiveRow.")

    print("\n¡Todas las pruebas de adaptabilidad responsiva pasaron con éxito!")

if __name__ == "__main__":
    test_instanciar_vistas()

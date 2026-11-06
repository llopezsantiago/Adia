"""Módulo de compatibilidad:

La ventana de historial y exportación a Excel se unificó
directamente en la ventana de Movimientos (dashboard_view.py).
"""
from src.views.dashboard_view import crear_vista_dashboard as crear_vista_historial

__all__ = ["crear_vista_historial"]

import asyncio
import re
import threading
import weakref
import flet as ft
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_BG,
    COLOR_BORDER_SUBTLE,
    COLOR_EXPENSE,
    COLOR_INCOME,
    COLOR_ON_ACCENT,
    COLOR_SURFACE,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_WARN,
)
from src.theme.styles import gradiente_glass, sombra_glow

_TOAST_STATES: "weakref.WeakKeyDictionary[ft.Page, dict]" = weakref.WeakKeyDictionary()
_DIALOG_STACKS: "weakref.WeakKeyDictionary[ft.Page, list[dict]]" = weakref.WeakKeyDictionary()
_TOAST_ANIM = ft.Animation(220, ft.AnimationCurve.EASE_OUT_CUBIC)
_PREFIJO_EMOJI_RE = re.compile(r"^\s*(?:✅|✓|✔|⚠️|⚠|❌|🚫|ℹ️|ℹ)\s*")
_PALABRAS_ERROR = (
    "error",
    "fallo",
    "suspendid",
    "rechaz",
    "incorrect",
    "bloquead",
    "restringid",
    "sin conexión",
    "sin conexion",
    "no se pudo",
    "duplicad",
    "inválid",
    "invalid",
    "expirad",
    "revocad",
)


def _limpiar_texto_toast(mensaje: str) -> str:
    txt = str(mensaje or "").strip()
    limpio = _PREFIJO_EMOJI_RE.sub("", txt, count=1).strip()
    return limpio or txt


def _resolver_estilo_toast(mensaje: str, es_exito: bool, tipo: str = "auto") -> tuple[str, str, int]:
    """Retorna `(color_acento, icono_nombre, duracion_ms)` según el tipo de notificación."""
    t = str(tipo or "auto").strip().lower()
    if t == "auto":
        if es_exito:
            t = "success"
        else:
            raw = str(mensaje or "")
            raw_low = raw.lower()
            if ("⚠" in raw) and not any(p in raw_low for p in _PALABRAS_ERROR):
                t = "warn"
            else:
                t = "error"

    if t == "success":
        return COLOR_INCOME, ft.Icons.CHECK_CIRCLE_ROUNDED, 3200
    if t == "warn":
        return COLOR_WARN, ft.Icons.WARNING_AMBER_ROUNDED, 4000
    if t == "info":
        return COLOR_ACCENT, ft.Icons.INFO_OUTLINE_ROUNDED, 3400
    return COLOR_EXPENSE, ft.Icons.ERROR_OUTLINE_ROUNDED, 4500


def _obtener_pila_dialogos(page: ft.Page) -> list[dict]:
    try:
        pila = _DIALOG_STACKS.get(page)
        if pila is None:
            pila = []
            _DIALOG_STACKS[page] = pila
        return pila
    except TypeError:
        pila = getattr(page, "_adia_dialog_stack", None)
        if pila is None:
            pila = []
            setattr(page, "_adia_dialog_stack", pila)
        return pila


def _desapilar_dialogo(page: ft.Page, dialogo: ft.Control | None = None) -> None:
    if not page:
        return
    pila = _obtener_pila_dialogos(page)
    if not pila:
        return
    if dialogo is None:
        pila.pop()
        return
    for idx in range(len(pila) - 1, -1, -1):
        if pila[idx].get("dialogo") is dialogo:
            pila.pop(idx)
            return


def _adjuntar_toast_en_dialogo(page: ft.Page, dialogo: ft.AlertDialog) -> dict | None:
    """Inyecta un toast flotante Obsidian Glass (ft.Stack) encima del contenido del diálogo
    para que se vea exactamente como una notificación flotante dentro de la ventana abierta,
    sin empujar el contenido ni quedar detrás del modal."""
    if dialogo.content is None:
        return None
    estado_prev = getattr(dialogo, "_adia_inline_toast", None)
    if isinstance(estado_prev, dict):
        return estado_prev

    ico = ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, color=COLOR_INCOME, size=16)
    box = ft.Container(
        width=28,
        height=28,
        border_radius=ft.BorderRadius.all(9),
        bgcolor=ft.Colors.with_opacity(0.14, COLOR_INCOME),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_INCOME)),
        alignment=ft.Alignment(0, 0),
        content=ico,
    )
    lbl = ft.Text(
        "",
        size=11.5,
        weight=ft.FontWeight.W_600,
        color=COLOR_TEXT_PRIMARY,
        max_lines=3,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    estado_dlg: dict = {"seq": 0, "dialogo": dialogo}

    def _ocultar_dlg():
        pill_dlg.opacity = 0.0
        pill_dlg.offset = ft.Offset(0, -0.35)
        wrapper_dlg.visible = False
        wrapper_dlg.ignore_interactions = True
        _safe_update_toast(page, wrapper_dlg)

    def _cerrar_inline(_ev=None):
        estado_dlg["seq"] += 1
        _ocultar_dlg()

    pill_dlg = ft.Container(
        expand=True,
        gradient=gradiente_glass(),
        bgcolor=COLOR_SURFACE,
        border_radius=ft.BorderRadius.all(14),
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        border=ft.Border.all(1.2, ft.Colors.with_opacity(0.60, COLOR_INCOME)),
        shadow=[
            sombra_glow(COLOR_INCOME, blur=16, opacity=0.26),
            ft.BoxShadow(
                blur_radius=20,
                spread_radius=0,
                color=ft.Colors.with_opacity(0.70, COLOR_BG),
                offset=ft.Offset(0, 8),
            ),
        ],
        padding=ft.Padding.only(left=10, right=6, top=9, bottom=9),
        on_click=_cerrar_inline,
        opacity=0.0,
        offset=ft.Offset(0, -0.35),
        animate_opacity=_TOAST_ANIM,
        animate_offset=_TOAST_ANIM,
        content=ft.Row(
            spacing=9,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                box,
                ft.Container(expand=True, content=lbl),
                ft.Container(
                    width=24,
                    height=24,
                    border_radius=ft.BorderRadius.all(8),
                    alignment=ft.Alignment(0, 0),
                    on_click=_cerrar_inline,
                    content=ft.Icon(ft.Icons.CLOSE_ROUNDED, size=14, color=COLOR_TEXT_MUTED),
                ),
            ],
        ),
    )

    wrapper_dlg = ft.Container(
        top=4,
        left=0,
        right=0,
        visible=False,
        ignore_interactions=True,
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            controls=[pill_dlg],
        ),
    )

    orig_content = dialogo.content
    dialogo.content = ft.Stack(
        controls=[
            orig_content,
            wrapper_dlg,
        ]
    )
    estado_dlg.update(
        {
            "wrapper": wrapper_dlg,
            "pill": pill_dlg,
            "ico_badge": ico,
            "box_badge": box,
            "lbl_msg": lbl,
            "ocultar": _ocultar_dlg,
        }
    )
    setattr(dialogo, "_adia_inline_toast", estado_dlg)
    return estado_dlg


def abrir_dialogo(page: ft.Page, dialogo: ft.Control):
    """Abre un AlertDialog, DatePicker o diálogo de forma compatible con Flet 1.0+."""
    if not page or dialogo is None:
        return
    if isinstance(dialogo, ft.AlertDialog):
        estado_dlg = _adjuntar_toast_en_dialogo(page, dialogo)
        if estado_dlg is not None:
            pila = _obtener_pila_dialogos(page)
            if not any(item.get("dialogo") is dialogo for item in pila):
                pila.append(estado_dlg)
            if not getattr(dialogo, "_adia_dismiss_hooked", False):
                prev_dismiss = getattr(dialogo, "on_dismiss", None)

                def _on_dismiss_wrap(ev):
                    _desapilar_dialogo(page, dialogo)
                    if callable(prev_dismiss):
                        prev_dismiss(ev)

                dialogo.on_dismiss = _on_dismiss_wrap
                setattr(dialogo, "_adia_dismiss_hooked", True)
    if hasattr(page, "show_dialog"):
        page.show_dialog(dialogo)
    elif hasattr(page, "open"):
        page.open(dialogo)
    else:
        if hasattr(page, "overlay") and dialogo not in page.overlay:
            page.overlay.append(dialogo)
        dialogo.open = True
        page.update()


def _obtener_o_crear_toast(page: ft.Page) -> dict | None:
    if not hasattr(page, "overlay"):
        return None
    try:
        estado = _TOAST_STATES.get(page)
    except TypeError:
        estado = getattr(page, "_adia_toast_state", None)

    if estado is not None:
        return estado

    ico_badge = ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, color=COLOR_INCOME, size=17)
    box_badge = ft.Container(
        width=30,
        height=30,
        border_radius=ft.BorderRadius.all(10),
        bgcolor=ft.Colors.with_opacity(0.14, COLOR_INCOME),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.42, COLOR_INCOME)),
        alignment=ft.Alignment(0, 0),
        content=ico_badge,
    )
    lbl_msg = ft.Text(
        "",
        size=12,
        weight=ft.FontWeight.W_600,
        color=COLOR_TEXT_PRIMARY,
        max_lines=3,
        overflow=ft.TextOverflow.ELLIPSIS,
    )

    estado_nuevo: dict = {"seq": 0}

    def _cerrar_manual(_ev=None):
        estado_nuevo["seq"] += 1
        _ocultar_inmediato(page, estado_nuevo)

    btn_cerrar = ft.Container(
        width=26,
        height=26,
        border_radius=ft.BorderRadius.all(8),
        alignment=ft.Alignment(0, 0),
        on_click=_cerrar_manual,
        content=ft.Icon(ft.Icons.CLOSE_ROUNDED, size=15, color=COLOR_TEXT_MUTED),
    )

    pill = ft.Container(
        width=356,
        gradient=gradiente_glass(),
        border_radius=ft.BorderRadius.all(16),
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        border=ft.Border.all(1.2, ft.Colors.with_opacity(0.60, COLOR_INCOME)),
        shadow=[
            sombra_glow(COLOR_INCOME, blur=16, opacity=0.26),
            ft.BoxShadow(
                blur_radius=18,
                spread_radius=0,
                color=ft.Colors.with_opacity(0.65, COLOR_BG),
                offset=ft.Offset(0, 6),
            ),
        ],
        padding=ft.Padding.only(left=11, right=8, top=10, bottom=10),
        on_click=_cerrar_manual,
        opacity=0.0,
        offset=ft.Offset(0, -0.35),
        animate_opacity=_TOAST_ANIM,
        animate_offset=_TOAST_ANIM,
        content=ft.Row(
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                box_badge,
                ft.Container(expand=True, content=lbl_msg),
                btn_cerrar,
            ],
        ),
    )

    try:
        plat = getattr(page, "platform", None)
        es_movil = bool(plat and hasattr(plat, "is_mobile") and plat.is_mobile())
    except Exception:
        es_movil = False

    # Contenedor compacto anclado justo debajo del header (sin SafeArea expansivo ni BackdropFilter)
    wrapper = ft.Container(
        top=92 if es_movil else 64,
        left=14,
        right=14,
        visible=False,
        ignore_interactions=True,
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            controls=[pill],
        ),
    )

    estado_nuevo.update(
        {
            "wrapper": wrapper,
            "pill": pill,
            "ico_badge": ico_badge,
            "box_badge": box_badge,
            "lbl_msg": lbl_msg,
        }
    )

    try:
        _TOAST_STATES[page] = estado_nuevo
    except TypeError:
        setattr(page, "_adia_toast_state", estado_nuevo)

    return estado_nuevo


def _safe_update_toast(page: ft.Page, wrapper: ft.Control):
    try:
        wrapper.update()
    except Exception:
        try:
            page.update()
        except Exception:
            pass


def _ocultar_inmediato(page: ft.Page, estado: dict):
    pill = estado["pill"]
    wrapper = estado["wrapper"]
    pill.opacity = 0.0
    pill.offset = ft.Offset(0, -0.35)
    wrapper.visible = False
    wrapper.ignore_interactions = True
    try:
        if hasattr(page, "overlay") and wrapper in page.overlay:
            page.overlay.remove(wrapper)
        page.update()
    except Exception:
        _safe_update_toast(page, wrapper)


def mostrar_snackbar(
    page: ft.Page,
    mensaje: str,
    es_exito: bool = True,
    *,
    tipo: str = "auto",
    duracion_ms: int | None = None,
):
    """Muestra un Obsidian Glass Top Toast flotante arriba-centrado (sin tapar navegación ni modales)."""
    if not page:
        return

    color_sem, icono_sem, dur_default = _resolver_estilo_toast(mensaje, es_exito, tipo=tipo)
    dur_final = int(duracion_ms) if duracion_ms and int(duracion_ms) > 0 else dur_default
    texto_limpio = _limpiar_texto_toast(mensaje)

    # Si hay un AlertDialog abierto en primer plano, mostrar notificación flotante SOBRE el modal activo
    pila_dlg = _obtener_pila_dialogos(page)
    if pila_dlg:
        top_dlg = pila_dlg[-1]
        wrapper_dlg = top_dlg["wrapper"]
        pill_dlg = top_dlg["pill"]
        top_dlg["ico_badge"].icon = icono_sem
        top_dlg["ico_badge"].color = color_sem
        top_dlg["box_badge"].bgcolor = ft.Colors.with_opacity(0.14, color_sem)
        top_dlg["box_badge"].border = ft.Border.all(1, ft.Colors.with_opacity(0.45, color_sem))
        top_dlg["lbl_msg"].value = texto_limpio
        pill_dlg.border = ft.Border.all(1.2, ft.Colors.with_opacity(0.60, color_sem))
        pill_dlg.shadow = [
            sombra_glow(color_sem, blur=16, opacity=0.26),
            ft.BoxShadow(
                blur_radius=20,
                spread_radius=0,
                color=ft.Colors.with_opacity(0.70, COLOR_BG),
                offset=ft.Offset(0, 8),
            ),
        ]
        top_dlg["seq"] += 1
        mi_seq_dlg = top_dlg["seq"]
        wrapper_dlg.visible = True
        wrapper_dlg.ignore_interactions = False
        pill_dlg.opacity = 1.0
        pill_dlg.offset = ft.Offset(0, 0)
        _safe_update_toast(page, wrapper_dlg)

        dur_seg_dlg = max(1.0, dur_final / 1000.0)
        if hasattr(page, "run_task"):
            async def _auto_ocultar_dlg():
                await asyncio.sleep(dur_seg_dlg)
                if top_dlg["seq"] != mi_seq_dlg:
                    return
                pill_dlg.opacity = 0.0
                pill_dlg.offset = ft.Offset(0, -0.35)
                _safe_update_toast(page, pill_dlg)
                await asyncio.sleep(0.24)
                if top_dlg["seq"] != mi_seq_dlg:
                    return
                top_dlg["ocultar"]()

            try:
                page.run_task(_auto_ocultar_dlg)
                return
            except Exception:
                pass
        return

    estado = _obtener_o_crear_toast(page)
    if estado is None:
        # Fallback defensivo solo para páginas mock sin `overlay`
        snack = ft.SnackBar(
            content=ft.Text(texto_limpio, color=COLOR_TEXT_PRIMARY, weight=ft.FontWeight.W_600),
            bgcolor=COLOR_SURFACE,
            behavior=ft.SnackBarBehavior.FLOATING,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(14)),
            duration=dur_final,
        )
        abrir_dialogo(page, snack)
        return

    wrapper = estado["wrapper"]
    pill = estado["pill"]
    ico_badge = estado["ico_badge"]
    box_badge = estado["box_badge"]
    lbl_msg = estado["lbl_msg"]

    # Ajustar ancho de la cápsula al viewport real sin desbordar pantallas angostas
    try:
        w_pag = getattr(page, "width", None) or 0
        if w_pag and float(w_pag) > 220:
            pill.width = min(364, max(240, int(float(w_pag) - 28)))
        else:
            pill.width = 344
    except Exception:
        pill.width = 344

    # Aplicar tema semántico Obsidian Glass
    ico_badge.icon = icono_sem
    ico_badge.color = color_sem
    box_badge.bgcolor = ft.Colors.with_opacity(0.14, color_sem)
    box_badge.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, color_sem))
    lbl_msg.value = texto_limpio
    pill.border = ft.Border.all(1, ft.Colors.with_opacity(0.48, color_sem))
    pill.shadow = [
        sombra_glow(color_sem, blur=18, opacity=0.22),
        ft.BoxShadow(
            blur_radius=20,
            spread_radius=0,
            color=ft.Colors.with_opacity(0.55, COLOR_BG),
            offset=ft.Offset(0, 8),
        ),
    ]

    # Garantizar z-index superior moviéndolo al final del overlay
    try:
        if wrapper in page.overlay:
            page.overlay.remove(wrapper)
        page.overlay.append(wrapper)
    except Exception:
        pass

    estado["seq"] += 1
    mi_seq = estado["seq"]

    wrapper.visible = True
    wrapper.ignore_interactions = False
    pill.opacity = 1.0
    pill.offset = ft.Offset(0, 0)

    try:
        page.update()
    except Exception:
        _safe_update_toast(page, wrapper)

    dur_seg = max(1.0, dur_final / 1000.0)

    if hasattr(page, "run_task"):
        async def _auto_ocultar():
            await asyncio.sleep(dur_seg)
            if estado["seq"] != mi_seq:
                return
            pill.opacity = 0.0
            pill.offset = ft.Offset(0, -0.35)
            _safe_update_toast(page, wrapper)
            await asyncio.sleep(0.24)
            if estado["seq"] != mi_seq:
                return
            _ocultar_inmediato(page, estado)

        try:
            page.run_task(_auto_ocultar)
            return
        except Exception:
            pass

    def _timer_ocultar():
        if estado["seq"] != mi_seq:
            return
        _ocultar_inmediato(page, estado)

    t = threading.Timer(dur_seg, _timer_ocultar)
    t.daemon = True
    t.start()


def mostrar_alerta(page: ft.Page, titulo: str, mensaje: str):
    """Muestra un modal de alerta con diseño Obsidian Glass compatible con Flet 1.0+."""
    if not page:
        return
    dlg = ft.AlertDialog(
        bgcolor=COLOR_BG,
        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
        title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=8),
        content_padding=ft.Padding.only(left=18, right=18, top=4, bottom=10),
        actions_padding=ft.Padding.only(left=18, right=18, bottom=16, top=6),
        title=ft.Row(
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Container(
                    width=34,
                    height=34,
                    border_radius=ft.BorderRadius.all(10),
                    bgcolor=ft.Colors.with_opacity(0.14, COLOR_EXPENSE),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_EXPENSE)),
                    alignment=ft.Alignment(0, 0),
                    content=ft.Icon(
                        ft.Icons.WARNING_AMBER_ROUNDED,
                        color=COLOR_EXPENSE,
                        size=19,
                    ),
                ),
                ft.Column(
                    expand=True,
                    spacing=1,
                    controls=[
                        ft.Text(
                            str(titulo),
                            weight=ft.FontWeight.BOLD,
                            size=15,
                            color=COLOR_TEXT_PRIMARY,
                            max_lines=2,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Text("Aviso del sistema", size=10, color=COLOR_TEXT_MUTED),
                    ],
                ),
            ],
        ),
        content=ft.Container(
            width=320,
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            border_radius=ft.BorderRadius.all(14),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            padding=ft.Padding.all(13),
            content=ft.Text(
                _limpiar_texto_toast(str(mensaje)),
                size=13,
                color=COLOR_TEXT_PRIMARY,
            ),
        ),
        actions=[
            ft.FilledButton(
                content=ft.Text("Entendido", weight=ft.FontWeight.BOLD),
                style=ft.ButtonStyle(
                    bgcolor=COLOR_ACCENT,
                    color=COLOR_ON_ACCENT,
                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                ),
                on_click=lambda _: cerrar_dialogo(page, dlg),
            )
        ],
    )
    abrir_dialogo(page, dlg)


def cerrar_dialogo(page: ft.Page, dialogo: ft.Control = None):
    """Cierra el diálogo o modal activo compatible con Flet 1.0+."""
    _desapilar_dialogo(page, dialogo)
    if hasattr(page, "pop_dialog"):
        page.pop_dialog()
    elif hasattr(page, "close"):
        page.close(dialogo)
    elif dialogo is not None:
        dialogo.open = False
        dialogo.update()
    else:
        page.update()

# src/views/business_view.py
"""Centro de Mando Administrativo (Business Hub) para Adia Mobile.

Estructura modular con pestañas internas:
- Pestaña 0: Tesorería FX (Compra/Venta de Divisas y Arqueo de Billeteras)
- Pestaña 1: Conciliación Bancaria Automática
- Pestaña 2: Gestión (Datos de Empresa, Operadores, Exportación Excel y Seguridad)
"""

import asyncio
from datetime import datetime
import threading
import flet as ft
from src.core.session import SessionManager
from src.services.auth_service import cambiar_password_dueno, cerrar_sesion_activa
from src.database.database import (
    actualizar_datos_negocio_db,
    guardar_configuracion,
    obtener_configuracion,
    obtener_negocio_por_id,
    obtener_todas_las_transacciones,
)
from src.api.config_remoto import (
    obtener_url_servidor,
    diagnosticar_enlace_remoto,
    obtener_url_en_cache,
)
from src.api import facturacion_client as api_fact
from src.components.owner_pin_guard import exigir_pin_dueno
from src.components.segmented_tabs import CyberSegmentedTabs
from src.services import fiscal_service
from src.utils.currency_input import formatear_monto_ve
from src.utils.feedback import abrir_dialogo, mostrar_snackbar, cerrar_dialogo
from src.utils.excel_exporter import generar_reporte_excel_bytes
from src.views.fx_treasury_component import crear_componente_tesoreria_fx
from src.views.reconciliation_view import crear_vista_conciliacion
from src.theme.colors import (
    COLOR_BG,
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_ACCENT,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_WARN,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_ON_ACCENT,
    COLOR_BORDER,
    COLOR_BORDER_SUBTLE,
)
from src.theme.styles import gradiente_glass, gradiente_holo


def crear_vista_negocio(
    page: ft.Page,
    file_picker: ft.FilePicker = None,
    ir_a_pestana=None,
    on_logout=None,
    on_cambio_balance=None,
    subpestana_inicial: int = 0,
    on_cambio_seguridad=None,
):
    """Vista principal de Administración y Negocio estructurada como Hub Modular."""

    sesion_actual = SessionManager.obtener_sesion() or {}
    negocio_id = sesion_actual.get("negocio_id", 1)
    negocio_info = obtener_negocio_por_id(negocio_id) if negocio_id else None

    nombre_guardado = (
        (negocio_info.get("nombre_comercio") if negocio_info else None)
        or sesion_actual.get("nombre_negocio")
        or obtener_configuracion("nombre_negocio", "Comercializadora Central")
    )
    rif_guardado = (
        (negocio_info.get("rif") if negocio_info else None)
        or obtener_configuracion("rif_negocio", "J-50123456-0")
    )
    codigo_vinculacion = (
        (negocio_info.get("codigo_vinculacion") if negocio_info else None)
        or sesion_actual.get("codigo_negocio", "")
    )
    nombre_admin = sesion_actual.get("nombre_usuario", "Administrador")
    estado_empresa = {"nombre": nombre_guardado, "rif": rif_guardado}

    # Callback para notificar cambios de balance ejecutados en Tesorería FX
    def al_cambiar_balance_fx():
        if page:
            setattr(page, "_balance_modificado", True)
        if callable(on_cambio_balance):
            try:
                on_cambio_balance()
            except Exception:
                pass

    # Contenedor dinámico de la sub-vista activa dentro del Hub
    cuerpo_subvista = ft.Container(expand=True)
    pestaña_activa = 0  # 0: Tesorería FX, 1: Conciliación, 2: Gestión

    # ==========================================
    # MODALES Y ACCIONES DE GESTIÓN (PESTAÑA 2)
    # ==========================================
    txt_nombre_empresa = ft.Text(
        nombre_guardado,
        size=14,
        weight=ft.FontWeight.BOLD,
        color=ft.Colors.WHITE,
    )
    txt_rif_empresa = ft.Text(
        f"RIF: {rif_guardado}\nAdmin: {nombre_admin}",
        size=11,
        color=COLOR_TEXT_MUTED,
    )

    def _altura_modal(base: int = 360) -> int:
        try:
            alto_pag = float(getattr(page, "height", 0) or 0)
            if alto_pag > 0:
                return max(260, min(base, int(alto_pag * 0.62)))
        except Exception:
            pass
        return base

    def modal_editar_empresa(e):
        info_reciente = obtener_negocio_por_id(negocio_id) if negocio_id else None
        val_nombre = (info_reciente.get("nombre_comercio") if info_reciente else None) or estado_empresa["nombre"]
        val_rif = (info_reciente.get("rif") if info_reciente else None) or estado_empresa["rif"]
        val_direccion = (info_reciente.get("direccion") if info_reciente else None) or ""
        val_telefono = (info_reciente.get("telefono") if info_reciente else None) or ""

        borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10))
        padding_campo = ft.Padding.symmetric(horizontal=12, vertical=10)

        input_nombre = ft.TextField(
            label="Razón Social",
            hint_text="Ej. El Éxito C.A.",
            value=val_nombre,
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.BUSINESS_OUTLINED,
            content_padding=padding_campo,
        )
        input_rif = ft.TextField(
            label="RIF Fiscal",
            hint_text="Ej. J-30330479-3",
            value=val_rif,
            capitalization=ft.TextCapitalization.CHARACTERS,
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.BADGE_OUTLINED,
            content_padding=padding_campo,
        )
        input_direccion = ft.TextField(
            label="Domicilio Fiscal",
            value=val_direccion,
            hint_text="Av. Principal, Local 4, Caracas",
            multiline=True,
            min_lines=2,
            max_lines=3,
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.LOCATION_ON_OUTLINED,
            content_padding=padding_campo,
        )
        input_telefono = ft.TextField(
            label="Teléfono del Comercio",
            value=val_telefono,
            hint_text="Ej. 0414-0000000",
            keyboard_type=ft.KeyboardType.PHONE,
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.PHONE_OUTLINED,
            content_padding=padding_campo,
        )

        # Tarjeta 1: Identidad Comercial
        card_identidad = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Text("IDENTIDAD COMERCIAL", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    input_nombre,
                    input_rif,
                ],
            ),
        )

        # Tarjeta 2: Ubicación y Contacto (Facturas SENIAT)
        card_contacto = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Text("DOMICILIO Y CONTACTO", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    input_direccion,
                    input_telefono,
                ],
            ),
        )

        # Tarjeta 3: Logo propio del comercio para Notas de Entrega PDF
        from src.utils.nota_entrega_pdf import (
            cargar_logo_empresa_bytes,
            eliminar_logo_empresa,
            guardar_logo_empresa_bytes,
            validar_imagen_logo,
        )

        logo_estado = {"bytes": cargar_logo_empresa_bytes(negocio_id), "modificado": False}

        def _construir_preview_logo() -> ft.Control:
            if logo_estado["bytes"]:
                return ft.Container(
                    width=52,
                    height=52,
                    border_radius=ft.BorderRadius.all(10),
                    bgcolor=ft.Colors.WHITE,
                    padding=ft.Padding.all(4),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                    alignment=ft.Alignment(0, 0),
                    content=ft.Image(
                        src=logo_estado["bytes"],
                        width=44,
                        height=44,
                        fit=ft.BoxFit.CONTAIN,
                    ),
                )
            return ft.Container(
                width=52,
                height=52,
                border_radius=ft.BorderRadius.all(10),
                bgcolor=COLOR_SURFACE_HIGH,
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                alignment=ft.Alignment(0, 0),
                content=ft.Icon(ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED, color=COLOR_TEXT_MUTED, size=22),
            )

        preview_logo_box = ft.Container(content=_construir_preview_logo())
        lbl_logo_estado = ft.Text(
            "Logo propio activo en tus PDFs" if logo_estado["bytes"] else "Sin logo cargado (se usan las iniciales del comercio)",
            size=10,
            color=COLOR_INCOME if logo_estado["bytes"] else COLOR_TEXT_MUTED,
        )
        btn_quitar_logo = ft.IconButton(
            ft.Icons.DELETE_OUTLINE_ROUNDED,
            icon_color=COLOR_EXPENSE,
            icon_size=18,
            tooltip="Quitar logo",
            visible=bool(logo_estado["bytes"]),
        )

        def _refrescar_preview_logo():
            preview_logo_box.content = _construir_preview_logo()
            tiene = bool(logo_estado["bytes"])
            lbl_logo_estado.value = (
                "Logo propio activo en tus PDFs"
                if tiene
                else "Sin logo cargado (se usan las iniciales del comercio)"
            )
            lbl_logo_estado.color = COLOR_INCOME if tiene else COLOR_TEXT_MUTED
            btn_quitar_logo.visible = tiene
            try:
                card_logo_empresa.update()
            except Exception:
                pass

        def _quitar_logo(_ev):
            logo_estado["bytes"] = None
            logo_estado["modificado"] = True
            _refrescar_preview_logo()

        btn_quitar_logo.on_click = _quitar_logo

        async def _subir_logo(_ev):
            if not file_picker:
                mostrar_snackbar(page, "⚠️ Selector de imágenes no disponible.", es_exito=False)
                return
            try:
                archivos = await file_picker.pick_files(
                    dialog_title="Seleccionar logo de tu empresa (PNG o JPG)",
                    file_type=ft.FilePickerFileType.IMAGE,
                    allow_multiple=False,
                    with_data=True,
                )
                if not archivos:
                    return
                f_sel = archivos[0]
                raw = getattr(f_sel, "bytes", None)
                if not raw and getattr(f_sel, "path", None):
                    with open(f_sel.path, "rb") as fh:
                        raw = fh.read()
                if not raw:
                    mostrar_snackbar(page, "⚠️ No se pudo leer la imagen seleccionada.", es_exito=False)
                    return
                ok_v, msg_v = validar_imagen_logo(raw)
                if not ok_v:
                    mostrar_snackbar(page, f"⚠️ {msg_v}", es_exito=False)
                    return
                logo_estado["bytes"] = raw
                logo_estado["modificado"] = True
                _refrescar_preview_logo()
                mostrar_snackbar(page, "✅ Logo cargado. Pulsa Guardar para aplicarlo.", es_exito=True)
            except Exception as ex_l:
                mostrar_snackbar(page, f"⚠️ Error al cargar logo: {ex_l}", es_exito=False)

        card_logo_empresa = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=8,
                controls=[
                    ft.Text("LOGO DEL COMERCIO (NOTAS DE ENTREGA PDF)", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=10,
                        controls=[
                            preview_logo_box,
                            ft.Column(
                                expand=True,
                                spacing=4,
                                controls=[
                                    lbl_logo_estado,
                                    ft.Row(
                                        spacing=4,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        controls=[
                                            ft.OutlinedButton(
                                                content=ft.Row(
                                                    spacing=5,
                                                    tight=True,
                                                    controls=[
                                                        ft.Icon(ft.Icons.UPLOAD_ROUNDED, size=14, color=COLOR_ACCENT),
                                                        ft.Text("Subir logo", size=11, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                                                    ],
                                                ),
                                                height=32,
                                                style=ft.ButtonStyle(
                                                    side=ft.BorderSide(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                                                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(10)),
                                                    padding=ft.Padding.symmetric(horizontal=10, vertical=0),
                                                ),
                                                on_click=lambda ev: page.run_task(_subir_logo, ev),
                                            ),
                                            btn_quitar_logo,
                                        ],
                                    ),
                                ],
                            ),
                        ],
                    ),
                ],
            ),
        )

        def guardar_empresa(ev):
            nuevo_n = (input_nombre.value or "").strip() or "Comercializadora Central"
            nuevo_r = (input_rif.value or "").strip().upper() or "J-50123456-0"
            nueva_dir = (input_direccion.value or "").strip()
            nuevo_tel = (input_telefono.value or "").strip()

            actualizar_datos_negocio_db(
                negocio_id,
                nuevo_n,
                nuevo_r,
                direccion=nueva_dir,
                telefono=nuevo_tel,
            )
            if logo_estado["modificado"]:
                if logo_estado["bytes"]:
                    guardar_logo_empresa_bytes(negocio_id, logo_estado["bytes"])
                else:
                    eliminar_logo_empresa(negocio_id)
            estado_empresa["nombre"] = nuevo_n
            estado_empresa["rif"] = nuevo_r

            def _sync_neg_sync():
                err_fiscal = None
                if codigo_vinculacion:
                    try:
                        import src.services.cloud_sync_service as cloud_sync
                        cloud_sync.sincronizar_negocio_cloud({
                            "codigo_vinculacion": codigo_vinculacion,
                            "nombre_comercio": nuevo_n,
                            "rif": nuevo_r,
                            "direccion": nueva_dir,
                            "telefono": nuevo_tel,
                        })
                    except Exception:
                        pass
                try:
                    res_f = api_fact.asegurar_negocio_remoto(
                        nombre_comercio=nuevo_n,
                        rif=nuevo_r,
                        direccion=nueva_dir,
                        telefono=nuevo_tel,
                    )
                    if not res_f.get("ok"):
                        err_fiscal = res_f.get("error") or "Sin enlace con servidor fiscal"
                except Exception as exc_f:
                    err_fiscal = str(exc_f)
                return err_fiscal

            if page and hasattr(page, "run_task"):
                async def _sync_neg_async():
                    err_f = await asyncio.to_thread(_sync_neg_sync)
                    if err_f:
                        mostrar_snackbar(
                            page,
                            f"⚠️ Guardado localmente, pero no sincronizó con servidor fiscal: {err_f}",
                            es_exito=False,
                        )
                page.run_task(_sync_neg_async)
            else:
                threading.Thread(target=_sync_neg_sync, daemon=True).start()

            txt_nombre_empresa.value = nuevo_n
            txt_rif_empresa.value = f"RIF: {nuevo_r}\nAdmin: {nombre_admin}"
            try:
                txt_nombre_empresa.update()
                txt_rif_empresa.update()
            except Exception:
                pass

            cerrar_dialogo(page, modal_empresa)
            mostrar_snackbar(page, "Datos del negocio y domicilio fiscal actualizados", es_exito=True)

        modal_empresa = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=8),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=4),
            title=ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=34,
                        height=34,
                        border_radius=ft.BorderRadius.all(10),
                        gradient=gradiente_holo(),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.STOREFRONT_ROUNDED, color=COLOR_ACCENT, size=18),
                    ),
                    ft.Column(
                        spacing=1,
                        controls=[
                            ft.Text("Datos de la Empresa", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("Identidad y Facturación SENIAT", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=330,
                height=_altura_modal(420),
                padding=ft.Padding.only(top=6, right=6),
                content=ft.Column(
                    spacing=12,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[card_identidad, card_contacto, card_logo_empresa],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_empresa)),
                ft.FilledButton(
                    "Guardar",
                    style=ft.ButtonStyle(
                        bgcolor=COLOR_ACCENT,
                        color=COLOR_ON_ACCENT,
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                    ),
                    on_click=guardar_empresa,
                ),
            ],
        )
        abrir_dialogo(page, modal_empresa)

    def modal_cambio_clave(e):
        borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10))
        padding_campo = ft.Padding.symmetric(horizontal=12, vertical=10)

        txt_old = ft.TextField(
            label="Contraseña actual",
            password=True,
            can_reveal_password=True,
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.LOCK_OUTLINE_ROUNDED,
            content_padding=padding_campo,
        )
        txt_new = ft.TextField(
            label="Nueva contraseña (mín. 6 caracteres)",
            password=True,
            can_reveal_password=True,
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.VPN_KEY_OUTLINED,
            content_padding=padding_campo,
        )
        txt_confirm = ft.TextField(
            label="Confirmar nueva contraseña",
            password=True,
            can_reveal_password=True,
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.VERIFIED_USER_OUTLINED,
            content_padding=padding_campo,
        )

        card_credenciales = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Text("CREDENCIALES DE ADMINISTRADOR", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    txt_old,
                    txt_new,
                    txt_confirm,
                ],
            ),
        )

        def guardar_clave(ev):
            if not (txt_confirm.value or "").strip():
                mostrar_snackbar(page, "⚠️ Debes confirmar la nueva contraseña maestra", es_exito=False)
                return
            if (txt_new.value or "") != (txt_confirm.value or ""):
                mostrar_snackbar(page, "⚠️ La nueva contraseña y su confirmación no coinciden", es_exito=False)
                return

            admin_uid = sesion_actual.get("usuario_id")
            ok, msg = cambiar_password_dueno(
                password_actual=txt_old.value or "",
                nueva_password=txt_new.value or "",
                admin_id=admin_uid,
                negocio_id=negocio_id,
            )
            if not ok:
                mostrar_snackbar(page, msg, es_exito=False)
                return

            cerrar_dialogo(page, modal_clave)
            mostrar_snackbar(page, msg, es_exito=True)

        modal_clave = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=8),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=4),
            title=ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=34,
                        height=34,
                        border_radius=ft.BorderRadius.all(10),
                        gradient=gradiente_holo(),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.PASSWORD_ROUNDED, color=COLOR_ACCENT, size=18),
                    ),
                    ft.Column(
                        spacing=1,
                        controls=[
                            ft.Text("Contraseña Maestra", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("Seguridad de la cuenta Admin", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=330,
                height=_altura_modal(255),
                padding=ft.Padding.only(top=6, right=6),
                content=ft.Column(
                    spacing=10,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[card_credenciales],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_clave)),
                ft.FilledButton(
                    "Guardar",
                    style=ft.ButtonStyle(
                        bgcolor=COLOR_ACCENT,
                        color=COLOR_ON_ACCENT,
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                    ),
                    on_click=guardar_clave,
                ),
            ],
        )
        abrir_dialogo(page, modal_clave)

    switch_tile_lock = ft.Switch(
        value=SessionManager.es_bloqueo_habilitado(),
        active_color=COLOR_ACCENT,
    )
    ico_tile_lock = ft.Icon(
        ft.Icons.LOCK_ROUNDED,
        color=COLOR_ACCENT if SessionManager.es_bloqueo_habilitado() else COLOR_TEXT_MUTED,
        size=22,
    )

    def modal_configurar_app_lock(e=None, estado_deseado: bool | None = None):
        esta_activo = (
            bool(estado_deseado)
            if estado_deseado is not None
            else SessionManager.es_bloqueo_habilitado()
        )
        tiene_pin_guardado = bool(SessionManager.obtener_pin_admin_hash())
        borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10))
        padding_campo = ft.Padding.symmetric(horizontal=12, vertical=10)

        txt_pin_lock = ft.TextField(
            label="PIN (4 dígitos)",
            hint_text="••••",
            password=True,
            can_reveal_password=True,
            max_length=4,
            keyboard_type=ft.KeyboardType.NUMBER,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.LOCK_OUTLINE_ROUNDED,
            content_padding=padding_campo,
            border=borde_campo,
        )
        txt_pin_lock_confirm = ft.TextField(
            label="Confirmar PIN",
            hint_text="••••",
            password=True,
            can_reveal_password=True,
            max_length=4,
            keyboard_type=ft.KeyboardType.NUMBER,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.VERIFIED_USER_OUTLINED,
            content_padding=padding_campo,
            border=borde_campo,
        )

        lbl_estado_lock = ft.Text(
            "Activo · Solicita PIN al abrir la app" if esta_activo else "Inactivo · Acceso directo sin PIN",
            size=10,
            color=COLOR_INCOME if esta_activo else COLOR_TEXT_MUTED,
        )
        switch_lock_activo = ft.Switch(
            value=esta_activo,
            active_color=COLOR_ACCENT,
        )

        card_estado_lock = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(
                1,
                ft.Colors.with_opacity(0.42, COLOR_ACCENT) if esta_activo else COLOR_BORDER_SUBTLE,
            ),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=8,
                controls=[
                    ft.Column(
                        expand=True,
                        spacing=2,
                        controls=[
                            ft.Text(
                                "Exigir bloqueo al entrar",
                                size=13,
                                weight=ft.FontWeight.W_600,
                                color=COLOR_TEXT_PRIMARY,
                            ),
                            lbl_estado_lock,
                        ],
                    ),
                    switch_lock_activo,
                ],
            ),
        )

        def _sincronizar_ui_biometria_modal():
            act = bool(switch_lock_activo.value)
            ok_bio = estado_bio_cfg["soportada"]
            if ok_bio:
                sw_huella_lock.disabled = not act
                if not act:
                    sw_huella_lock.value = False
                ico_huella_cfg.color = COLOR_ACCENT if act else COLOR_TEXT_MUTED
                lbl_huella_sub.value = (
                    "Desbloqueo rápido con sensor biométrico (PIN como respaldo)"
                    if act
                    else "Activa primero el bloqueo de aplicación para usar tu huella"
                )
                card_biometria.border = ft.Border.all(
                    1,
                    ft.Colors.with_opacity(0.32, COLOR_ACCENT) if act else COLOR_BORDER_SUBTLE,
                )
            else:
                sw_huella_lock.disabled = True
            try:
                card_biometria.update()
            except Exception:
                pass

        def _on_toggle_lock(_ev):
            act = bool(switch_lock_activo.value)
            lbl_estado_lock.value = (
                "Activo · Solicita PIN al abrir la app" if act else "Inactivo · Acceso directo sin PIN"
            )
            lbl_estado_lock.color = COLOR_INCOME if act else COLOR_TEXT_MUTED
            card_estado_lock.border = ft.Border.all(
                1,
                ft.Colors.with_opacity(0.42, COLOR_ACCENT) if act else COLOR_BORDER_SUBTLE,
            )
            try:
                card_estado_lock.update()
            except Exception:
                pass
            _sincronizar_ui_biometria_modal()

        switch_lock_activo.on_change = _on_toggle_lock

        badge_pin_color = COLOR_INCOME if tiene_pin_guardado else COLOR_ACCENT
        badge_pin_estado = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.14, badge_pin_color),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, badge_pin_color)),
            border_radius=ft.BorderRadius.all(8),
            padding=ft.Padding.symmetric(horizontal=7, vertical=2),
            content=ft.Text(
                "PIN ACTIVO" if tiene_pin_guardado else "REQUERIDO",
                size=9,
                weight=ft.FontWeight.BOLD,
                color=badge_pin_color,
            ),
        )

        card_pin_admin = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Text(
                                "PIN DE ADMINISTRADOR",
                                size=10,
                                weight=ft.FontWeight.W_700,
                                color=COLOR_TEXT_MUTED,
                            ),
                            badge_pin_estado,
                        ],
                    ),
                    ft.Text(
                        "Déjalo vacío para conservar tu PIN actual."
                        if tiene_pin_guardado
                        else "Define 4 dígitos numéricos para proteger tu sesión.",
                        size=11,
                        color=COLOR_TEXT_MUTED,
                    ),
                    txt_pin_lock,
                    txt_pin_lock_confirm,
                ],
            ),
        )

        from src.services.biometrics_service import verificar_soporte_biometria_async

        ico_huella_cfg = ft.Icon(ft.Icons.FINGERPRINT_ROUNDED, size=18, color=COLOR_TEXT_MUTED)
        lbl_huella_sub = ft.Text(
            "Verificando sensor biométrico...",
            size=10,
            color=COLOR_TEXT_MUTED,
            max_lines=2,
        )
        sw_huella_lock = ft.Switch(
            value=SessionManager.es_huella_habilitada(),
            active_color=COLOR_ACCENT,
            disabled=True,
            scale=0.82,
        )
        estado_bio_cfg = {"soportada": False}

        card_biometria = ft.Container(
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            border_radius=ft.BorderRadius.all(14),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=8,
                controls=[
                    ft.Row(
                        expand=True,
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ico_huella_cfg,
                            ft.Column(
                                expand=True,
                                spacing=1,
                                controls=[
                                    ft.Text(
                                        "Desbloqueo con huella",
                                        size=12,
                                        weight=ft.FontWeight.W_600,
                                        color=COLOR_TEXT_PRIMARY,
                                    ),
                                    lbl_huella_sub,
                                ],
                            ),
                        ],
                    ),
                    sw_huella_lock,
                ],
            ),
        )

        async def _cargar_estado_biometria():
            ok_bio, msg_bio = await verificar_soporte_biometria_async(page)
            estado_bio_cfg["soportada"] = ok_bio
            if ok_bio:
                _sincronizar_ui_biometria_modal()
            else:
                ico_huella_cfg.color = COLOR_TEXT_MUTED
                lbl_huella_sub.value = msg_bio
                lbl_huella_sub.color = COLOR_TEXT_MUTED
                sw_huella_lock.disabled = True
                try:
                    card_biometria.update()
                except Exception:
                    pass

        def _sincronizar_tile_lock():
            hab_actual = SessionManager.es_bloqueo_habilitado()
            switch_tile_lock.value = hab_actual
            ico_tile_lock.color = COLOR_ACCENT if hab_actual else COLOR_TEXT_MUTED
            try:
                switch_tile_lock.update()
                ico_tile_lock.update()
            except Exception:
                pass

        def cancelar_config_lock(ev):
            cerrar_dialogo(page, modal_lock)
            _sincronizar_tile_lock()

        def guardar_config_lock(ev):
            activo = bool(switch_lock_activo.value)
            p1 = (txt_pin_lock.value or "").strip()
            p2 = (txt_pin_lock_confirm.value or "").strip()

            if p1 or p2 or (activo and not SessionManager.obtener_pin_admin_hash()):
                if len(p1) != 4 or not p1.isdigit():
                    mostrar_snackbar(page, "⚠️ El PIN debe constar exactamente de 4 dígitos numéricos.", es_exito=False)
                    return
                if p1 != p2:
                    mostrar_snackbar(page, "⚠️ Los PINs ingresados no coinciden.", es_exito=False)
                    return

            SessionManager.establecer_bloqueo_habilitado(activo, p1 if p1 else None)
            if estado_bio_cfg["soportada"]:
                SessionManager.establecer_huella_habilitada(bool(sw_huella_lock.value) and activo)
            elif not activo:
                SessionManager.establecer_huella_habilitada(False)
            cerrar_dialogo(page, modal_lock)
            _sincronizar_tile_lock()
            if callable(on_cambio_seguridad):
                try:
                    on_cambio_seguridad()
                except Exception:
                    pass
            mostrar_snackbar(page, "✅ Seguridad de App Lock actualizada correctamente", es_exito=True)

        modal_lock = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            on_dismiss=lambda _: _sincronizar_tile_lock(),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=8),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=4),
            title=ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=34,
                        height=34,
                        border_radius=ft.BorderRadius.all(10),
                        gradient=gradiente_holo(),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.SHIELD_ROUNDED, color=COLOR_ACCENT, size=18),
                    ),
                    ft.Column(
                        spacing=1,
                        controls=[
                            ft.Text("Bloqueo de Aplicación", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("Protección con PIN y Huella al abrir la app", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=340,
                height=_altura_modal(395),
                padding=ft.Padding.only(top=6, right=6),
                content=ft.Column(
                    scroll=ft.ScrollMode.ADAPTIVE,
                    spacing=12,
                    controls=[
                        card_estado_lock,
                        card_pin_admin,
                        card_biometria,
                    ],
                    tight=True,
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=cancelar_config_lock),
                ft.FilledButton(
                    "Guardar",
                    style=ft.ButtonStyle(
                        bgcolor=COLOR_ACCENT,
                        color=COLOR_ON_ACCENT,
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                    ),
                    on_click=guardar_config_lock,
                ),
            ],
        )
        abrir_dialogo(page, modal_lock)
        if page and hasattr(page, "run_task"):
            page.run_task(_cargar_estado_biometria)

    switch_tile_lock.on_change = lambda ev: modal_configurar_app_lock(
        ev, estado_deseado=bool(switch_tile_lock.value)
    )

    # Diagnóstico de enlace OCR Supabase
    url_inicial = obtener_url_en_cache()
    icono_enlace_c = ft.Icon(
        ft.Icons.CLOUD_DONE_ROUNDED if url_inicial else ft.Icons.CLOUD_QUEUE_ROUNDED,
        color=COLOR_INCOME if url_inicial else COLOR_ACCENT,
        size=22,
    )
    contenedor_icono_enlace = ft.Container(
        width=38,
        height=38,
        border_radius=ft.BorderRadius.all(10),
        bgcolor=ft.Colors.with_opacity(0.12, COLOR_INCOME if url_inicial else COLOR_ACCENT),
        alignment=ft.Alignment(0, 0),
        content=icono_enlace_c,
    )
    badge_texto_enlace = ft.Text("EN CACHÉ" if url_inicial else "COMPROBAR", size=9, weight=ft.FontWeight.BOLD, color=COLOR_INCOME if url_inicial else COLOR_ACCENT)
    badge_enlace = ft.Container(
        content=badge_texto_enlace,
        padding=ft.Padding.symmetric(horizontal=6, vertical=2),
        border_radius=ft.BorderRadius.all(6),
        bgcolor=ft.Colors.with_opacity(0.12, COLOR_INCOME if url_inicial else COLOR_ACCENT),
    )
    txt_subtitulo_enlace = ft.Text(
        f"Túnel: {url_inicial[:28]}..." if url_inicial else "Toca para diagnosticar conexión con servidor OCR",
        size=11,
        color=COLOR_TEXT_MUTED,
    )

    async def ejecutar_diagnostico_enlace(ev=None):
        badge_texto_enlace.value = "PROBANDO..."
        badge_texto_enlace.color = COLOR_ACCENT
        badge_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_ACCENT)
        txt_subtitulo_enlace.value = "Consultando endpoint en Supabase..."
        try:
            badge_enlace.update()
            txt_subtitulo_enlace.update()
        except Exception:
            pass

        diag = await asyncio.to_thread(diagnosticar_enlace_remoto)
        if diag.get("ok"):
            icono_enlace_c.icon = ft.Icons.CLOUD_DONE_ROUNDED
            icono_enlace_c.color = COLOR_INCOME
            contenedor_icono_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_INCOME)
            badge_texto_enlace.value = "EN LÍNEA"
            badge_texto_enlace.color = COLOR_INCOME
            badge_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_INCOME)
            txt_subtitulo_enlace.value = f"✓ {diag.get('url', '')[:30]}... ({diag.get('latencia_ms', 0)} ms)"
            mostrar_snackbar(page, "✅ Enlace OCR verificado correctamente", es_exito=True)
        else:
            icono_enlace_c.icon = ft.Icons.CLOUD_OFF_ROUNDED
            icono_enlace_c.color = COLOR_EXPENSE
            contenedor_icono_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_EXPENSE)
            badge_texto_enlace.value = "ERROR"
            badge_texto_enlace.color = COLOR_EXPENSE
            badge_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_EXPENSE)
            msg_err = diag.get("mensaje") or diag.get("error") or "Sin conexión con servidor OCR"
            det_err = diag.get("detalle") or ""
            txt_subtitulo_enlace.value = f"⚠️ {msg_err}" + (f" ({det_err})" if det_err else "")
            mostrar_snackbar(page, f"⚠️ {msg_err}. {det_err}".strip(), es_exito=False)

        try:
            contenedor_icono_enlace.update()
            badge_enlace.update()
            txt_subtitulo_enlace.update()
        except Exception:
            pass

    # Exportación Contable a Excel
    async def exportar_excel(ev):
        if not file_picker:
            mostrar_snackbar(page, "⚠️ Selector de archivos no disponible en este dispositivo.", es_exito=False)
            return

        fecha_str = datetime.now().strftime("%Y%m%d")
        nom_sanitizado = nombre_guardado.replace(" ", "_").replace("/", "_")

        try:
            todas_tx = await asyncio.to_thread(obtener_todas_las_transacciones, negocio_id)
            exito, excel_bytes, msg = await asyncio.to_thread(generar_reporte_excel_bytes, todas_tx)
            if not exito or not excel_bytes:
                mostrar_snackbar(page, f"⚠️ {msg}", es_exito=False)
                return

            path_salida = await file_picker.save_file(
                dialog_title="Exportar Reporte Contable a Excel",
                file_name=f"Reporte_Contable_{nom_sanitizado}_{fecha_str}.xlsx",
                allowed_extensions=["xlsx"],
                src_bytes=excel_bytes,
            )
            if path_salida:
                mostrar_snackbar(page, f"✅ Se exportaron {len(todas_tx)} transacciones a Excel exitosamente.", es_exito=True)
        except Exception as ex:
            mostrar_snackbar(page, f"Error al exportar: {ex}", es_exito=False)

    def confirmar_cerrar_sesion(ev):
        dlg_logout = ft.AlertDialog(
            title=ft.Text("Cerrar Sesión"),
            content=ft.Text("¿Estás seguro de que deseas salir del centro de administración?", size=13),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_logout)),
                ft.FilledButton(
                    "Salir",
                    style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                    on_click=lambda _: (
                        cerrar_dialogo(page, dlg_logout),
                        cerrar_sesion_activa(),
                        on_logout() if on_logout else (setattr(page, "route", "/login"), page.update()),
                    ),
                ),
            ],
        )
        abrir_dialogo(page, dlg_logout)

    # Modal de Configuración Imprenta Digital TFHKA (protegido por PIN de Dueño)
    def modal_config_tfhka(ev=None):
        def _abrir_modal_autorizado():
            borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10))
            padding_campo = ft.Padding.symmetric(horizontal=12, vertical=10)

            lbl_estado = ft.Text(
                "Consultando configuración TFHKA...",
                size=11,
                color=COLOR_TEXT_MUTED,
                expand=True,
            )
            ico_estado = ft.Icon(ft.Icons.CLOUD_SYNC_ROUNDED, size=16, color=COLOR_ACCENT)
            banner_estado = ft.Container(
                bgcolor=COLOR_SURFACE,
                border_radius=ft.BorderRadius.all(12),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                content=ft.Row(
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[ico_estado, lbl_estado],
                ),
            )

            lbl_url_activa = ft.Text(
                f"Endpoint: {fiscal_service.TFHKA_DEMO_URL}",
                size=10,
                color=COLOR_TEXT_MUTED,
            )

            def _al_cambiar_entorno(env_val):
                url_def = (
                    fiscal_service.TFHKA_PROD_URL
                    if env_val == "prod"
                    else fiscal_service.TFHKA_DEMO_URL
                )
                lbl_url_activa.value = f"Endpoint: {url_def}"
                try:
                    lbl_url_activa.update()
                except Exception:
                    pass

            seg_entorno = CyberSegmentedTabs(
                items=[
                    ("demo", "Demo", ft.Icons.SCIENCE_ROUNDED),
                    ("prod", "Producción", ft.Icons.VERIFIED_ROUNDED),
                ],
                initial_value="demo",
                on_change=_al_cambiar_entorno,
            )

            txt_usuario = ft.TextField(
                label="Usuario API TFHKA",
                hint_text="Usuario provisto por The Factory HKA",
                border=borde_campo,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=13,
                prefix_icon=ft.Icons.PERSON_OUTLINE_ROUNDED,
                content_padding=padding_campo,
            )
            txt_clave = ft.TextField(
                label="Clave API TFHKA",
                hint_text="Se cifra en el Gateway; nunca se guarda en el teléfono",
                password=True,
                can_reveal_password=True,
                border=borde_campo,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=13,
                prefix_icon=ft.Icons.VPN_KEY_OUTLINED,
                content_padding=padding_campo,
            )
            txt_serie = ft.TextField(
                label="Serie por defecto (opcional)",
                hint_text="Dejar vacío o ej. A",
                value="",
                max_length=16,
                capitalization=ft.TextCapitalization.CHARACTERS,
                border=borde_campo,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=13,
                prefix_icon=ft.Icons.TAG_ROUNDED,
                content_padding=padding_campo,
            )

            lbl_spe_tfhka = ft.Text(
                "IGTF 3% desactivado",
                size=10,
                color=COLOR_TEXT_MUTED,
            )
            sw_spe_tfhka = ft.Switch(value=False, active_color=COLOR_ACCENT)

            def _toggle_spe(_e=None):
                act = bool(sw_spe_tfhka.value)
                lbl_spe_tfhka.value = (
                    "IGTF 3% activo únicamente en pagos en divisas"
                    if act
                    else "IGTF 3% desactivado (Contribuyente Ordinario)"
                )
                lbl_spe_tfhka.color = COLOR_INCOME if act else COLOR_TEXT_MUTED
                try:
                    lbl_spe_tfhka.update()
                except Exception:
                    pass

            sw_spe_tfhka.on_change = _toggle_spe

            card_entorno = ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=8,
                    controls=[
                        ft.Text("ENTORNO IMPRENTA DIGITAL", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                        seg_entorno,
                        lbl_url_activa,
                    ],
                ),
            )

            card_creds = ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=10,
                    controls=[
                        ft.Text("CREDENCIALES TFHKA (SOLO GATEWAY)", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                        txt_usuario,
                        txt_clave,
                        txt_serie,
                    ],
                ),
            )

            card_spe = ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Column(
                            expand=True,
                            spacing=2,
                            controls=[
                                ft.Text("Sujeto Pasivo Especial (SPE)", size=13, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY),
                                lbl_spe_tfhka,
                            ],
                        ),
                        sw_spe_tfhka,
                    ],
                ),
            )

            card_alicuotas_legales = ft.Container(
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                border_radius=ft.BorderRadius.all(14),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=3,
                    controls=[
                        ft.Text(
                            "ALÍCUOTAS LEGALES SENIAT (FIJAS)",
                            size=9,
                            weight=ft.FontWeight.W_700,
                            color=COLOR_TEXT_MUTED,
                        ),
                        ft.Text(
                            "IVA: General 16% · Reducida 8% · Adicional 31% · Exento 0%",
                            size=10,
                            color=COLOR_TEXT_PRIMARY,
                        ),
                        ft.Text(
                            "IGTF: 3% (solo sobre pagos en divisas cuando SPE está activo)",
                            size=10,
                            color=COLOR_TEXT_MUTED,
                        ),
                    ],
                ),
            )

            col_numeraciones = ft.Column(
                spacing=6,
                controls=[
                    ft.Text("Consultando rangos de numeración...", size=10, color=COLOR_TEXT_MUTED)
                ],
            )
            lbl_alerta_num = ft.Text("", size=10, weight=ft.FontWeight.BOLD, color=COLOR_WARN, visible=False)

            async def _cargar_numeraciones():
                res_n = await asyncio.to_thread(fiscal_service.listar_numeraciones_tfhka)
                col_numeraciones.controls.clear()
                if res_n.get("ok") and isinstance(res_n.get("data"), dict):
                    dn = res_n["data"]
                    entries = dn.get("entries") or []
                    if not entries:
                        col_numeraciones.controls.append(
                            ft.Text("Sin rangos activos reportados por TFHKA.", size=10, color=COLOR_TEXT_MUTED)
                        )
                    else:
                        for ent in entries[:4]:
                            rem = int(ent.get("remaining") or 0)
                            col_rem = COLOR_EXPENSE if rem <= 0 else (COLOR_WARN if rem <= 50 else COLOR_INCOME)
                            titulo_r = str(ent.get("title") or f"Rango {ent.get('start_number')} - {ent.get('end_number')}")
                            col_numeraciones.controls.append(
                                ft.Container(
                                    bgcolor=COLOR_SURFACE_HIGH,
                                    border=ft.Border.all(1, ft.Colors.with_opacity(0.35, col_rem)),
                                    border_radius=ft.BorderRadius.all(10),
                                    padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                                    content=ft.Row(
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        controls=[
                                            ft.Column(
                                                expand=True,
                                                spacing=1,
                                                controls=[
                                                    ft.Text(titulo_r, size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_PRIMARY, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                                    ft.Text(
                                                        f"Actual: {ent.get('current_number', 0)} · Hasta: {ent.get('end_number', 0)}",
                                                        size=9,
                                                        color=COLOR_TEXT_MUTED,
                                                    ),
                                                ],
                                            ),
                                            ft.Container(
                                                bgcolor=ft.Colors.with_opacity(0.15, col_rem),
                                                border_radius=ft.BorderRadius.all(8),
                                                padding=ft.Padding.symmetric(horizontal=7, vertical=3),
                                                content=ft.Text(f"{rem:,} disp.", size=9, weight=ft.FontWeight.BOLD, color=col_rem),
                                            ),
                                        ],
                                    ),
                                )
                            )
                    low = bool(dn.get("low_threshold_alert"))
                    min_r = dn.get("min_remaining")
                    lbl_alerta_num.visible = low
                    if low:
                        lbl_alerta_num.value = f"⚠️ Quedan pocos números de control ({min_r}). Asigne un nuevo rango."
                else:
                    col_numeraciones.controls.append(
                        ft.Text("Guarde credenciales TFHKA para consultar rangos.", size=10, color=COLOR_TEXT_MUTED)
                    )
                    lbl_alerta_num.visible = False
                for c in (col_numeraciones, lbl_alerta_num):
                    try:
                        c.update()
                    except Exception:
                        pass

            def _abrir_asignar_rango(_e=None):
                borde = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10))
                dd_tipo_r = ft.Dropdown(
                    label="Tipo de documento",
                    value="01",
                    bgcolor=COLOR_SURFACE_HIGH,
                    border=borde,
                    text_size=12,
                    options=[
                        ft.dropdown.Option("01", "Factura Digital"),
                        ft.dropdown.Option("02", "Nota de Crédito"),
                        ft.dropdown.Option("03", "Nota de Débito"),
                        ft.dropdown.Option("04", "Guía de Despacho / Orden"),
                        ft.dropdown.Option("05", "Retención de IVA"),
                        ft.dropdown.Option("06", "Retención de ISLR"),
                    ],
                )
                txt_serie_r = ft.TextField(
                    label="Serie (opcional)",
                    value=(txt_serie.value or "").strip().upper(),
                    border=borde,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=12,
                )
                txt_ini_r = ft.TextField(
                    label="Desde N°",
                    keyboard_type=ft.KeyboardType.NUMBER,
                    border=borde,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=12,
                    expand=1,
                )
                txt_fin_r = ft.TextField(
                    label="Hasta N°",
                    keyboard_type=ft.KeyboardType.NUMBER,
                    border=borde,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=12,
                    expand=1,
                )

                async def _confirmar_rango(_ev):
                    try:
                        ini_v = int((txt_ini_r.value or "").strip())
                        fin_v = int((txt_fin_r.value or "").strip())
                        if ini_v < 1 or fin_v < ini_v:
                            raise ValueError()
                    except ValueError:
                        mostrar_snackbar(page, "Ingrese un rango numérico válido (Desde ≤ Hasta).", es_exito=False)
                        return
                    res_a = await asyncio.to_thread(
                        fiscal_service.asignar_numeraciones_tfhka,
                        doc_type=dd_tipo_r.value or "01",
                        series=txt_serie_r.value or "",
                        start_number=ini_v,
                        end_number=fin_v,
                    )
                    if res_a.get("ok"):
                        cerrar_dialogo(page, dlg_rango)
                        mostrar_snackbar(page, "✅ Rango de numeración asignado en TFHKA.", es_exito=True)
                        await _cargar_numeraciones()
                    else:
                        mostrar_snackbar(page, f"⚠️ {res_a.get('error', 'No se pudo asignar el rango')}", es_exito=False)

                dlg_rango = ft.AlertDialog(
                    bgcolor=COLOR_BG,
                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(20)),
                    title=ft.Text("Asignar Rango de Control", size=14, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                    content=ft.Container(
                        width=310,
                        content=ft.Column(
                            tight=True,
                            spacing=10,
                            controls=[dd_tipo_r, txt_serie_r, ft.Row([txt_ini_r, txt_fin_r], spacing=8)],
                        ),
                    ),
                    actions=[
                        ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_rango)),
                        ft.FilledButton(
                            "Asignar",
                            style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color=COLOR_ON_ACCENT),
                            on_click=_confirmar_rango,
                        ),
                    ],
                )
                abrir_dialogo(page, dlg_rango)

            async def _sincronizar_correlativo(_e=None):
                res_s = await asyncio.to_thread(
                    fiscal_service.sincronizar_correlativo_tfhka,
                    doc_type="01",
                    series=(txt_serie.value or "").strip().upper(),
                )
                if res_s.get("ok") and isinstance(res_s.get("data"), dict):
                    ds = res_s["data"]
                    mostrar_snackbar(
                        page,
                        f"✅ Correlativo sincronizado · Último en HKA: #{ds.get('provider_last_number', 0)} · Local: #{ds.get('local_sequence_after', 0)}",
                        es_exito=True,
                    )
                    await _cargar_numeraciones()
                else:
                    mostrar_snackbar(page, f"⚠️ {res_s.get('error', 'Error sincronizando correlativo')}", es_exito=False)

            card_numeraciones = ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=8,
                    controls=[
                        ft.Text("CONTROL DE NUMERACIONES HKA", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                        lbl_alerta_num,
                        col_numeraciones,
                        ft.Row(
                            spacing=8,
                            controls=[
                                ft.OutlinedButton(
                                    "Asignar Rango",
                                    icon=ft.Icons.ADD_CHART_ROUNDED,
                                    expand=True,
                                    style=ft.ButtonStyle(
                                        padding=ft.Padding.symmetric(horizontal=8),
                                        side=ft.BorderSide(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                                        color=COLOR_ACCENT,
                                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(10)),
                                    ),
                                    on_click=_abrir_asignar_rango,
                                ),
                                ft.OutlinedButton(
                                    "Sincronizar",
                                    icon=ft.Icons.SYNC_ROUNDED,
                                    expand=True,
                                    style=ft.ButtonStyle(
                                        padding=ft.Padding.symmetric(horizontal=8),
                                        side=ft.BorderSide(1, ft.Colors.with_opacity(0.45, COLOR_INCOME)),
                                        color=COLOR_INCOME,
                                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(10)),
                                    ),
                                    on_click=_sincronizar_correlativo,
                                ),
                            ],
                        ),
                    ],
                ),
            )

            btn_probar = ft.FilledButton(
                content=ft.Text("Probar Conexión"),
                style=ft.ButtonStyle(
                    bgcolor=COLOR_ACCENT,
                    color=COLOR_ON_ACCENT,
                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                ),
            )

            async def _cargar_tfhka():
                res = await asyncio.to_thread(fiscal_service.obtener_config_tfhka)
                if res.get("ok") and isinstance(res.get("data"), dict):
                    d = res["data"]
                    env = str(d.get("environment") or "demo")
                    seg_entorno.select(env, notify=False)
                    lbl_url_activa.value = f"Endpoint: {d.get('base_url') or fiscal_service.TFHKA_DEMO_URL}"
                    txt_usuario.value = str(d.get("username") or "")
                    txt_serie.value = str(d.get("default_series") or "")
                    sw_spe_tfhka.value = bool(d.get("is_spe", False))
                    _toggle_spe()
                    lbl_estado.value = f"Configurado ({env.upper()}) · Token {'activo' if d.get('token_cached') else 'pendiente'}"
                    lbl_estado.color = COLOR_INCOME
                    ico_estado.icon = ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED
                    ico_estado.color = COLOR_INCOME
                elif res.get("ok") and res.get("data") is None:
                    lbl_estado.value = "Sin credenciales TFHKA registradas aún."
                    lbl_estado.color = COLOR_TEXT_MUTED
                    ico_estado.icon = ft.Icons.INFO_OUTLINE_ROUNDED
                    ico_estado.color = COLOR_ACCENT
                else:
                    lbl_estado.value = f"⚠️ {res.get('error', 'Sin conexión con Gateway Fiscal')}"
                    lbl_estado.color = COLOR_EXPENSE
                    ico_estado.icon = ft.Icons.CLOUD_OFF_ROUNDED
                    ico_estado.color = COLOR_EXPENSE
                for c in (banner_estado, card_entorno, card_creds, card_spe):
                    try:
                        c.update()
                    except Exception:
                        pass
                await _cargar_numeraciones()

            async def _probar_guardar(_e):
                user = (txt_usuario.value or "").strip()
                pwd = txt_clave.value or ""
                if not user or not pwd:
                    mostrar_snackbar(
                        page,
                        "⚠️ Ingrese el usuario y la clave de TFHKA para probar la conexión.",
                        es_exito=False,
                    )
                    return

                btn_probar.disabled = True
                btn_probar.content = ft.Text("Probando...")
                lbl_estado.value = "Autenticando contra The Factory HKA..."
                lbl_estado.color = COLOR_ACCENT
                try:
                    btn_probar.update()
                    banner_estado.update()
                except Exception:
                    pass

                try:
                    env_sel = seg_entorno.value or "demo"
                    res = await asyncio.to_thread(
                        fiscal_service.probar_y_guardar_config_tfhka,
                        environment=env_sel,
                        username=user,
                        password=pwd,
                        default_series=(txt_serie.value or "").strip().upper(),
                        is_spe=bool(sw_spe_tfhka.value),
                    )
                    # Limpiar clave de memoria inmediatamente
                    txt_clave.value = ""
                    if res.get("ok"):
                        try:
                            from src.views.billing_view import invalidar_cache_facturacion
                            invalidar_cache_facturacion(solo_config=True)
                        except Exception:
                            pass
                        cerrar_dialogo(page, dlg_tfhka)
                        mostrar_snackbar(
                            page,
                            f"✅ Conexión TFHKA ({env_sel.upper()}) validada y credenciales cifradas en servidor.",
                            es_exito=True,
                        )
                    else:
                        err_msg = str(res.get("error") or "Error de autenticación en TFHKA")
                        lbl_estado.value = f"⚠️ {err_msg}"
                        lbl_estado.color = COLOR_EXPENSE
                        ico_estado.icon = ft.Icons.ERROR_OUTLINE_ROUNDED
                        ico_estado.color = COLOR_EXPENSE
                        mostrar_snackbar(page, f"⚠️ {err_msg}", es_exito=False)
                finally:
                    btn_probar.disabled = False
                    btn_probar.content = ft.Text("Probar Conexión")
                    for c in (btn_probar, txt_clave, banner_estado):
                        try:
                            c.update()
                        except Exception:
                            pass

            btn_probar.on_click = _probar_guardar

            dlg_tfhka = ft.AlertDialog(
                bgcolor=COLOR_BG,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
                title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
                content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=8),
                actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=4),
                title=ft.Row(
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Container(
                            width=34,
                            height=34,
                            border_radius=ft.BorderRadius.all(10),
                            gradient=gradiente_holo(),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Icon(ft.Icons.CLOUD_DONE_ROUNDED, color=COLOR_ACCENT, size=18),
                        ),
                        ft.Column(
                            spacing=1,
                            controls=[
                                ft.Text("Imprenta Digital TFHKA", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                                ft.Text("Providencia SNAT/2024/000102 · Nube", size=10, color=COLOR_TEXT_MUTED),
                            ],
                        ),
                    ],
                ),
                content=ft.Container(
                    width=330,
                    height=_altura_modal(430),
                    padding=ft.Padding.only(top=6, right=6),
                    content=ft.Column(
                        spacing=12,
                        scroll=ft.ScrollMode.AUTO,
                        controls=[banner_estado, card_entorno, card_creds, card_spe, card_numeraciones, card_alicuotas_legales],
                    ),
                ),
                actions_overflow_button_spacing=8,
                actions=[
                    ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_tfhka)),
                    btn_probar,
                ],
            )
            abrir_dialogo(page, dlg_tfhka)
            if page and hasattr(page, "run_task"):
                page.run_task(_cargar_tfhka)

        exigir_pin_dueno(
            page,
            titulo_accion="Configuración Fiscal TFHKA",
            descripcion="Autoriza el acceso para configurar credenciales de Imprenta Digital y régimen SPE.",
            on_autorizado=_abrir_modal_autorizado,
        )

    # Modal de Auditoría Fiscal Inmutable (solo ADMIN)
    def modal_auditoria_fiscal(ev=None):
        col_logs = ft.Column(
            spacing=8,
            controls=[ft.Text("Consultando registros de auditoría...", size=11, color=COLOR_TEXT_MUTED)],
        )

        def _fmt_ts_aud(raw_ts) -> str:
            if not raw_ts:
                return ""
            try:
                dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                return dt.strftime("%d/%m/%Y %H:%M")
            except Exception:
                return str(raw_ts)[:19]

        def _estilo_evento_aud(accion: str, entidad: str) -> tuple[str, str, str]:
            acc = str(accion or "").upper()
            ent = str(entidad or "").upper()
            if acc == "CONVERTIR_NE_A_TFHKA":
                return "NE → Factura TFHKA", "TFHKA", COLOR_ACCENT
            if acc == "EMITIR_TFHKA":
                if ent == "NOTA_CREDITO_TFHKA":
                    return "Nota de Crédito TFHKA", "NC", COLOR_EXPENSE
                return "Factura Digital TFHKA", "TFHKA", COLOR_INCOME
            if acc == "VERIFICAR_ESTADO_TFHKA":
                return "Verificación TFHKA", "VERIF", COLOR_INCOME
            if acc == "DUDOSO_TFHKA":
                return "Envío Dudoso TFHKA", "DUDOSA", COLOR_WARN
            if acc == "RECHAZADO_TFHKA":
                return "Rechazo TFHKA", "RECHAZO", COLOR_EXPENSE
            if acc == "CONCILIAR_PAGO_TFHKA":
                return "Cobro Conciliado TFHKA", "COBRO", COLOR_INCOME
            if acc == "REVERSAR_PAGO_TFHKA":
                return "Reverso Pago TFHKA", "REVERSO", COLOR_EXPENSE
            if acc == "CONCILIAR_PAGO":
                return "Cobro Conciliado", "COBRO", COLOR_INCOME
            if acc == "REVERSAR_PAGO":
                return "Reverso de Pago", "REVERSO", COLOR_EXPENSE
            if "NOTA_ENTREGA" in ent or "DOCUMENTO" in ent:
                return f"{acc.replace('_', ' ').title()}", "DOC", COLOR_WARN
            return f"{acc.replace('_', ' ').title()}", ent[:10] or "LOG", COLOR_ACCENT

        def _detalle_evento_aud(lg: dict) -> list[ft.Control]:
            det: list[ft.Control] = []
            dd = lg.get("datos_despues")
            if not isinstance(dd, dict):
                return det

            ent = str(lg.get("entidad") or "").upper()
            acc = str(lg.get("accion") or "").upper()

            if ent.endswith("_TFHKA") and ent != "PAGO_TFHKA":
                num = dd.get("internal_number")
                ctrl = dd.get("control_number")
                tot = dd.get("grand_total")
                cli = dd.get("customer_name")
                ne_orig = dd.get("notas_entrega_origen") or []

                linea1_partes = []
                if num:
                    pref = "NC" if dd.get("doc_type") == "02" else "FAC"
                    linea1_partes.append(f"{pref} #{num}")
                if ctrl:
                    linea1_partes.append(f"Ctrl {ctrl}")
                if tot is not None:
                    linea1_partes.append(f"Bs. {formatear_monto_ve(tot)}")
                if linea1_partes:
                    det.append(
                        ft.Text(
                            " · ".join(linea1_partes),
                            size=11,
                            weight=ft.FontWeight.W_600,
                            color=COLOR_ACCENT,
                            max_lines=2,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        )
                    )
                if cli:
                    det.append(
                        ft.Text(
                            f"{cli}" + (f" ({dd.get('customer_rif')})" if dd.get("customer_rif") else ""),
                            size=10,
                            color=COLOR_TEXT_PRIMARY,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        )
                    )
                if ne_orig:
                    det.append(
                        ft.Text(
                            f"Origen: {', '.join(str(x) for x in ne_orig)}",
                            size=10,
                            weight=ft.FontWeight.W_600,
                            color=COLOR_WARN,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        )
                    )
            elif ent == "PAGO_TFHKA" or acc in ("CONCILIAR_PAGO_TFHKA", "REVERSAR_PAGO_TFHKA"):
                partes = []
                if dd.get("internal_number"):
                    partes.append(f"FAC #{dd.get('internal_number')}")
                if dd.get("amount_bs") is not None:
                    partes.append(f"Bs. {formatear_monto_ve(dd.get('amount_bs'))}")
                if dd.get("reference"):
                    partes.append(f"Ref {dd.get('reference')}")
                if dd.get("document_payment_status"):
                    partes.append(str(dd.get("document_payment_status")))
                if partes:
                    det.append(
                        ft.Text(
                            " · ".join(partes),
                            size=10,
                            weight=ft.FontWeight.W_600,
                            color=COLOR_INCOME if "REVERSAR" not in acc else COLOR_EXPENSE,
                            max_lines=2,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        )
                    )
                if dd.get("reason"):
                    det.append(ft.Text(f"Motivo: {dd.get('reason')}", size=10, color=COLOR_TEXT_MUTED))
            else:
                num_v1 = dd.get("numero_documento") or dd.get("rif") or dd.get("razon_social")
                tot_v1 = dd.get("total_bs") or dd.get("monto_aplicado_bs")
                partes = []
                if num_v1:
                    partes.append(str(num_v1))
                if tot_v1 is not None:
                    partes.append(f"Bs. {formatear_monto_ve(tot_v1)}")
                if partes:
                    det.append(
                        ft.Text(
                            " · ".join(partes),
                            size=10,
                            weight=ft.FontWeight.W_600,
                            color=COLOR_TEXT_PRIMARY,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        )
                    )
            return det

        async def _cargar_logs(_e=None):
            col_logs.controls = [
                ft.Container(
                    padding=ft.Padding.symmetric(vertical=20),
                    alignment=ft.Alignment(0, 0),
                    content=ft.ProgressRing(width=22, height=22, color=COLOR_ACCENT),
                )
            ]
            try:
                col_logs.update()
            except Exception:
                pass

            res = await asyncio.to_thread(api_fact.listar_auditoria, limit=60)
            col_logs.controls.clear()
            if not res.get("ok"):
                col_logs.controls.append(
                    ft.Text(f"⚠️ {res.get('error', 'Sin conexión')}", size=11, color=COLOR_EXPENSE)
                )
            else:
                logs = res.get("data") or []
                if not logs:
                    col_logs.controls.append(
                        ft.Text("No existen eventos registrados aún.", size=11, color=COLOR_TEXT_MUTED)
                    )
                for lg in logs:
                    titulo_ev, tag_ev, col_ev = _estilo_evento_aud(
                        lg.get("accion", ""), lg.get("entidad", "")
                    )
                    detalles_ctrl = _detalle_evento_aud(lg)
                    col_logs.controls.append(
                        ft.Container(
                            gradient=gradiente_glass(),
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.symmetric(horizontal=11, vertical=9),
                            border_radius=ft.BorderRadius.all(13),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.26, col_ev)),
                            content=ft.Column(
                                spacing=3,
                                controls=[
                                    ft.Row(
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        spacing=6,
                                        controls=[
                                            ft.Text(
                                                titulo_ev,
                                                size=11,
                                                weight=ft.FontWeight.BOLD,
                                                color=COLOR_TEXT_PRIMARY,
                                                expand=True,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                            ft.Container(
                                                bgcolor=ft.Colors.with_opacity(0.14, col_ev),
                                                padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                                                border_radius=ft.BorderRadius.all(6),
                                                content=ft.Text(
                                                    tag_ev,
                                                    size=9,
                                                    weight=ft.FontWeight.BOLD,
                                                    color=col_ev,
                                                ),
                                            ),
                                        ],
                                    ),
                                    *detalles_ctrl,
                                    ft.Text(
                                        f"{lg.get('usuario_nombre') or 'Sistema'} ({lg.get('usuario_rol') or 'ADMIN'}) · {_fmt_ts_aud(lg.get('creado_en'))}",
                                        size=9,
                                        color=COLOR_TEXT_MUTED,
                                    ),
                                ],
                            ),
                        )
                    )
            try:
                col_logs.update()
            except Exception:
                pass

        dlg_aud = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=14, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=8),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=12, top=4),
            title=ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=34,
                        height=34,
                        border_radius=ft.BorderRadius.all(10),
                        gradient=gradiente_holo(),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.POLICY_ROUNDED, color=COLOR_ACCENT, size=18),
                    ),
                    ft.Column(
                        expand=True,
                        spacing=1,
                        controls=[
                            ft.Text("Auditoría Fiscal", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("TFHKA + Operaciones inmutables", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                    ft.IconButton(
                        ft.Icons.REFRESH_ROUNDED,
                        icon_size=18,
                        icon_color=COLOR_TEXT_MUTED,
                        tooltip="Actualizar auditoría",
                        on_click=lambda _: page.run_task(_cargar_logs) if (page and hasattr(page, "run_task")) else None,
                    ),
                ],
            ),
            content=ft.Container(
                width=330,
                height=_altura_modal(410),
                padding=ft.Padding.only(top=6, right=6),
                content=ft.Column(scroll=ft.ScrollMode.AUTO, controls=[col_logs]),
            ),
            actions=[
                ft.TextButton("Cerrar", on_click=lambda _: cerrar_dialogo(page, dlg_aud)),
            ],
        )
        abrir_dialogo(page, dlg_aud)
        if page and hasattr(page, "run_task"):
            page.run_task(_cargar_logs)

    # Vista interna de la Pestaña 2: Gestión
    def construir_vista_gestion() -> ft.Control:
        return ft.ListView(
            expand=True,
            spacing=14,
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
            controls=[
                # 1. Tarjeta Identidad del Negocio
                ft.Container(
                    bgcolor=COLOR_SURFACE,
                    border_radius=ft.BorderRadius.all(16),
                    padding=ft.Padding.all(16),
                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                    ink=True,
                    on_click=modal_editar_empresa,
                    content=ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=8,
                        controls=[
                            ft.Row(
                                spacing=12,
                                expand=True,
                                controls=[
                                    ft.Container(
                                        width=44,
                                        height=44,
                                        border_radius=ft.BorderRadius.all(12),
                                        bgcolor=ft.Colors.with_opacity(0.12, COLOR_ACCENT),
                                        alignment=ft.Alignment(0, 0),
                                        content=ft.Icon(ft.Icons.STOREFRONT_ROUNDED, color=COLOR_ACCENT, size=24),
                                    ),
                                    ft.Column(
                                        spacing=3,
                                        expand=True,
                                        controls=[
                                            txt_nombre_empresa,
                                            txt_rif_empresa,
                                        ],
                                    ),
                                ],
                            ),
                            ft.IconButton(
                                icon=ft.Icons.EDIT_OUTLINED,
                                icon_color=COLOR_ACCENT,
                                tooltip="Editar Datos del Negocio",
                                on_click=modal_editar_empresa,
                            ),
                        ],
                    ),
                ),

                # 2. Equipo y Operadores
                ft.Text("EQUIPO Y VINCULACIÓN", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                ft.Container(
                    bgcolor=COLOR_SURFACE,
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=6),
                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                    content=ft.ListTile(
                        content_padding=0,
                        leading=ft.Icon(ft.Icons.BADGE_ROUNDED, color=COLOR_ACCENT, size=22),
                        title=ft.Text("Código de Negocio y Operadores", size=13, weight=ft.FontWeight.W_600),
                        subtitle=ft.Text("Gestionar código ADIA-XXXX y accesos del equipo", size=11, color=COLOR_TEXT_MUTED),
                        trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT, color=COLOR_TEXT_MUTED, size=20),
                        on_click=lambda _: ir_a_pestana(5) if ir_a_pestana else None,
                    ),
                ),

                # 3. Exportación y Auditoría
                ft.Text("REPORTES Y ARQUEO", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                ft.Container(
                    bgcolor=COLOR_SURFACE,
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=6),
                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                    content=ft.Column(
                        spacing=0,
                        controls=[
                            ft.ListTile(
                                content_padding=0,
                                leading=ft.Icon(ft.Icons.TABLE_VIEW_ROUNDED, color=COLOR_INCOME, size=22),
                                title=ft.Text("Exportar Reporte a Excel (.xlsx)", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Text("Descargar libro contable con ventas, compras y conciliación", size=11, color=COLOR_TEXT_MUTED),
                                trailing=ft.Icon(ft.Icons.DOWNLOAD_ROUNDED, color=COLOR_INCOME, size=20),
                                on_click=exportar_excel,
                            ),
                            ft.Divider(color=COLOR_BORDER_SUBTLE, height=1),
                            ft.ListTile(
                                content_padding=0,
                                leading=ft.Icon(ft.Icons.CLOUD_DONE_ROUNDED, color=COLOR_INCOME, size=22),
                                title=ft.Text("Imprenta Digital TFHKA (Nube)", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Text("Entorno Demo/Prod, credenciales, serie y régimen SPE (IGTF)", size=11, color=COLOR_TEXT_MUTED),
                                trailing=ft.Icon(ft.Icons.LOCK_OUTLINE_ROUNDED, color=COLOR_ACCENT, size=18),
                                on_click=modal_config_tfhka,
                            ),
                            ft.Divider(color=COLOR_BORDER_SUBTLE, height=1),
                            ft.ListTile(
                                content_padding=0,
                                leading=ft.Icon(ft.Icons.POLICY_ROUNDED, color=COLOR_TEXT_MUTED, size=22),
                                title=ft.Text("Auditoría Fiscal Inmutable", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Text("Trazabilidad completa de emisiones, conversiones y cobros", size=11, color=COLOR_TEXT_MUTED),
                                trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT, color=COLOR_TEXT_MUTED, size=20),
                                on_click=modal_auditoria_fiscal,
                            ),
                        ],
                    ),
                ),

                # 4. Seguridad y Diagnóstico
                ft.Text("SEGURIDAD Y CONEXIÓN", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                ft.Container(
                    bgcolor=COLOR_SURFACE,
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=6),
                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                    content=ft.Column(
                        spacing=0,
                        controls=[
                            ft.ListTile(
                                content_padding=0,
                                leading=contenedor_icono_enlace,
                                title=ft.Text("Estado Enlace OCR", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Column(
                                    spacing=4,
                                    tight=True,
                                    controls=[
                                        ft.Row(
                                            spacing=6,
                                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                            controls=[
                                                badge_enlace,
                                                ft.Text("Supabase Cloud", size=10, color=COLOR_TEXT_MUTED),
                                            ],
                                        ),
                                        txt_subtitulo_enlace,
                                    ],
                                ),
                                trailing=ft.IconButton(
                                    icon=ft.Icons.REFRESH,
                                    icon_color=COLOR_TEXT_MUTED,
                                    tooltip="Probar conexión",
                                    on_click=ejecutar_diagnostico_enlace,
                                ),
                                on_click=ejecutar_diagnostico_enlace,
                            ),
                            ft.Divider(color=COLOR_BORDER_SUBTLE, height=1),
                            ft.ListTile(
                                content_padding=0,
                                leading=ico_tile_lock,
                                title=ft.Text("Bloqueo de Aplicación (App Lock)", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Text("Exigir PIN o Huella al reabrir la app", size=11, color=COLOR_TEXT_MUTED),
                                trailing=switch_tile_lock,
                                on_click=modal_configurar_app_lock,
                            ),
                            ft.Divider(color=COLOR_BORDER_SUBTLE, height=1),
                            ft.ListTile(
                                content_padding=0,
                                leading=ft.Icon(ft.Icons.LOCK_RESET_ROUNDED, color=COLOR_TEXT_MUTED, size=22),
                                title=ft.Text("Cambiar Contraseña Maestra", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Text("Modificar clave de acceso del administrador", size=11, color=COLOR_TEXT_MUTED),
                                trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT, color=COLOR_TEXT_MUTED, size=20),
                                on_click=modal_cambio_clave,
                            ),
                        ],
                    ),
                ),

                # 5. Salir
                ft.Container(height=6),
                ft.OutlinedButton(
                    content=ft.Row(
                        alignment=ft.MainAxisAlignment.CENTER,
                        spacing=8,
                        controls=[
                            ft.Icon(ft.Icons.LOGOUT, color=COLOR_EXPENSE, size=18),
                            ft.Text("Cerrar Sesión", color=COLOR_EXPENSE, weight=ft.FontWeight.BOLD, size=13),
                        ],
                    ),
                    style=ft.ButtonStyle(
                        side=ft.BorderSide(1.5, COLOR_EXPENSE),
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                    ),
                    height=46,
                    on_click=confirmar_cerrar_sesion,
                ),
                ft.Container(height=16),
            ],
        )

    # ==========================================
    # SELECTOR DE PESTAÑAS UNIFICADO (OBSIDIAN GLASS DOCK)
    # ==========================================
    def cambiar_pestana_interna(idx: int):
        nonlocal pestaña_activa
        pestaña_activa = idx
        barra_pestanas_hub.select(idx, notify=False)

        if idx == 0:
            cuerpo_subvista.content = crear_componente_tesoreria_fx(page, on_cambio_balance=al_cambiar_balance_fx)
        elif idx == 1:
            cuerpo_subvista.content = crear_vista_conciliacion(page, file_picker, ir_a_pestana)
        elif idx == 2:
            cuerpo_subvista.content = construir_vista_gestion()

        try:
            barra_pestanas_hub.update()
            cuerpo_subvista.update()
        except Exception:
            try:
                page.update()
            except Exception:
                pass

    barra_pestanas_hub = CyberSegmentedTabs(
        items=[
            (0, "Tesorería FX", ft.Icons.CURRENCY_EXCHANGE_ROUNDED),
            (1, "Conciliación", ft.Icons.VERIFIED_USER_ROUNDED),
            (2, "Gestión", ft.Icons.TUNE_ROUNDED),
        ],
        initial_value=subpestana_inicial if subpestana_inicial in (0, 1, 2) else 0,
        on_change=cambiar_pestana_interna,
        margin=ft.Margin.only(left=12, right=12, top=10, bottom=4),
    )

    # Vista inicial según subpestana_inicial (0: Tesorería FX, 1: Conciliación, 2: Gestión)
    cambiar_pestana_interna(subpestana_inicial if subpestana_inicial in (0, 1, 2) else 0)

    return ft.Column(
        expand=True,
        spacing=0,
        controls=[
            barra_pestanas_hub,
            cuerpo_subvista,
        ],
    )

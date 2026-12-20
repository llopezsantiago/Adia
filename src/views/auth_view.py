# src/views/auth_view.py
"""Vista de Autenticación, Onboarding y Acceso Adaptativo RBAC para Adia Mobile.

Permite al Dueño de Negocio Iniciar Sesión o Registrar su Empresa,
y al Empleado/Operador vincularse o ingresar con su Código de Negocio y PIN numérico de 4 dígitos.
"""

import asyncio
import flet as ft
from src.services.auth_service import (
    login_dueno,
    registrar_dueno,
    vincular_o_login_empleado,
)
from src.utils.feedback import mostrar_snackbar
from src.theme.colors import (
    COLOR_BG,
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_ACCENT,
    COLOR_ACCENT_SECONDARY,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_MUTED,
    COLOR_ON_ACCENT,
    COLOR_BORDER,
    COLOR_BORDER_SUBTLE,
)
from src.theme.styles import gradiente_glass, gradiente_holo, sombra_glow


def crear_vista_auth(page: ft.Page, on_login_success=None):
    """Crea la interfaz de bienvenida y selección de acceso por rol."""

    # Estado de la vista: 0 = Dueño, 1 = Empleado
    rol_seleccionado = 0
    # Modo del Dueño: 'LOGIN' o 'REGISTER'
    modo_dueno = "LOGIN"

    borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(12))

    # --- CAMPOS: DUEÑO - INICIAR SESIÓN ---
    txt_login_email = ft.TextField(
        label="Correo Electrónico",
        hint_text="admin@tuempresa.com",
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        keyboard_type=ft.KeyboardType.EMAIL,
        text_size=13,
        text_align=ft.TextAlign.CENTER,
        prefix_icon=ft.Icons.EMAIL_OUTLINED,
    )
    txt_login_pass = ft.TextField(
        label="Contraseña Maestra",
        password=True,
        can_reveal_password=True,
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        text_size=13,
        text_align=ft.TextAlign.CENTER,
        prefix_icon=ft.Icons.LOCK_OUTLINE_ROUNDED,
    )

    # --- CAMPOS: DUEÑO - REGISTRAR EMPRESA ---
    txt_reg_empresa = ft.TextField(
        label="Nombre del Comercio / Empresa",
        hint_text="Ej. Inversiones El Éxito C.A.",
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        text_size=13,
        text_align=ft.TextAlign.CENTER,
        prefix_icon=ft.Icons.STOREFRONT_OUTLINED,
    )
    txt_reg_rif = ft.TextField(
        label="RIF / Identificación Fiscal",
        hint_text="J-12345678-0",
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        capitalization=ft.TextCapitalization.CHARACTERS,
        text_size=13,
        text_align=ft.TextAlign.CENTER,
        prefix_icon=ft.Icons.BADGE_OUTLINED,
    )
    txt_reg_direccion = ft.TextField(
        label="Domicilio Fiscal (para Facturas)",
        hint_text="Ej. Av. Principal, Local 4, Caracas",
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        text_size=13,
        text_align=ft.TextAlign.CENTER,
        prefix_icon=ft.Icons.LOCATION_ON_OUTLINED,
    )
    txt_reg_dueno = ft.TextField(
        label="Nombre del Titular / Administrador",
        hint_text="Tu nombre y apellido",
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        text_size=13,
        text_align=ft.TextAlign.CENTER,
        prefix_icon=ft.Icons.PERSON_OUTLINE_ROUNDED,
    )
    txt_reg_email = ft.TextField(
        label="Correo Corporativo",
        hint_text="admin@tuempresa.com",
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        keyboard_type=ft.KeyboardType.EMAIL,
        text_size=13,
        text_align=ft.TextAlign.CENTER,
        prefix_icon=ft.Icons.EMAIL_OUTLINED,
    )
    txt_reg_pass = ft.TextField(
        label="Contraseña Maestra (Mín. 6 caracteres)",
        password=True,
        can_reveal_password=True,
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        text_size=13,
        text_align=ft.TextAlign.CENTER,
        prefix_icon=ft.Icons.LOCK_OUTLINE_ROUNDED,
    )

    # --- CAMPOS: EMPLEADO / OPERADOR ---
    txt_emp_codigo = ft.TextField(
        label="Código de Negocio",
        hint_text="ADIA-XXXX",
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        capitalization=ft.TextCapitalization.CHARACTERS,
        text_size=15,
        text_align=ft.TextAlign.CENTER,
        prefix_icon=ft.Icons.BUSINESS_ROUNDED,
    )
    txt_emp_nombre = ft.TextField(
        label="Nombre del Operador / Cajero",
        hint_text="Ej. Marcos",
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        text_size=13,
        text_align=ft.TextAlign.CENTER,
        prefix_icon=ft.Icons.PERSON_OUTLINE_ROUNDED,
    )
    txt_emp_pin = ft.TextField(
        label="PIN Numérico de Acceso (4 dígitos)",
        hint_text="••••",
        password=True,
        can_reveal_password=True,
        keyboard_type=ft.KeyboardType.NUMBER,
        max_length=4,
        border=borde_campo,
        bgcolor=COLOR_SURFACE_HIGH,
        text_align=ft.TextAlign.CENTER,
        text_size=18,
        prefix_icon=ft.Icons.PIN_ROUNDED,
    )

    # Contenedor dinámico del formulario activo
    contenedor_formulario = ft.Container()

    # --- EVENTOS DE ACCIÓN ---
    async def procesar_login_dueno(e):
        btn_submit_dueno.disabled = True
        btn_submit_dueno.content = "Iniciando sesión..."
        btn_submit_dueno.update()

        ok, msg, sesion = await asyncio.to_thread(
            login_dueno, txt_login_email.value, txt_login_pass.value
        )
        btn_submit_dueno.disabled = False
        btn_submit_dueno.content = "Ingresar como Administrador"
        btn_submit_dueno.update()

        if ok:
            mostrar_snackbar(page, msg, es_exito=True)
            if on_login_success:
                on_login_success(sesion)
        else:
            mostrar_snackbar(page, msg, es_exito=False)

    async def procesar_registro_dueno(e):
        btn_reg_dueno.disabled = True
        btn_reg_dueno.content = "Registrando empresa..."
        btn_reg_dueno.update()

        ok, msg, sesion = await asyncio.to_thread(
            registrar_dueno,
            txt_reg_empresa.value,
            txt_reg_rif.value,
            txt_reg_dueno.value,
            txt_reg_email.value,
            txt_reg_pass.value,
            txt_reg_direccion.value or "",
        )
        btn_reg_dueno.disabled = False
        btn_reg_dueno.content = "Registrar Empresa y Entrar"
        btn_reg_dueno.update()

        if ok:
            mostrar_snackbar(page, msg, es_exito=True)
            if on_login_success:
                on_login_success(sesion)
        else:
            mostrar_snackbar(page, msg, es_exito=False)

    async def procesar_login_empleado(e):
        btn_submit_empleado.disabled = True
        btn_submit_empleado.content = "Verificando acceso..."
        btn_submit_empleado.update()

        ok, msg, sesion = await asyncio.to_thread(
            vincular_o_login_empleado,
            txt_emp_codigo.value,
            txt_emp_nombre.value,
            txt_emp_pin.value,
        )
        btn_submit_empleado.disabled = False
        btn_submit_empleado.content = "Iniciar Turno de Trabajo"
        btn_submit_empleado.update()

        if ok:
            mostrar_snackbar(page, msg, es_exito=True)
            if on_login_success:
                on_login_success(sesion)
        else:
            mostrar_snackbar(page, msg, es_exito=False)

    # Botones principales
    btn_submit_dueno = ft.FilledButton(
        "Ingresar como Administrador",
        style=ft.ButtonStyle(
            bgcolor=COLOR_ACCENT,
            color=COLOR_ON_ACCENT,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
        ),
        height=48,
        on_click=procesar_login_dueno,
    )

    btn_reg_dueno = ft.FilledButton(
        "Registrar Empresa y Entrar",
        style=ft.ButtonStyle(
            bgcolor=COLOR_INCOME,
            color=COLOR_ON_ACCENT,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
        ),
        height=48,
        on_click=procesar_registro_dueno,
    )

    btn_submit_empleado = ft.FilledButton(
        "Iniciar Turno de Trabajo",
        style=ft.ButtonStyle(
            bgcolor=COLOR_ACCENT,
            color=COLOR_ON_ACCENT,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
        ),
        height=48,
        on_click=procesar_login_empleado,
    )

    txt_sub_login = ft.Text("Iniciar Sesión", size=12, weight=ft.FontWeight.W_600, no_wrap=True)
    btn_sub_login = ft.TextButton(
        content=txt_sub_login,
        style=ft.ButtonStyle(
            padding=ft.Padding.symmetric(horizontal=4, vertical=6),
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(10)),
        ),
        on_click=lambda _: cambiar_modo_dueno("LOGIN"),
    )
    txt_sub_reg = ft.Text("Registrar Empresa", size=12, weight=ft.FontWeight.W_600, no_wrap=True)
    btn_sub_reg = ft.TextButton(
        content=txt_sub_reg,
        style=ft.ButtonStyle(
            padding=ft.Padding.symmetric(horizontal=4, vertical=6),
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(10)),
        ),
        on_click=lambda _: cambiar_modo_dueno("REGISTER"),
    )

    def cambiar_modo_dueno(nuevo_modo: str):
        nonlocal modo_dueno
        modo_dueno = nuevo_modo
        actualizar_formulario()

    def actualizar_formulario():
        if rol_seleccionado == 0:
            # Vista Dueño de Negocio
            is_login = modo_dueno == "LOGIN"
            btn_sub_login.style.bgcolor = ft.Colors.with_opacity(0.18, COLOR_ACCENT) if is_login else ft.Colors.TRANSPARENT
            btn_sub_login.style.color = COLOR_ACCENT if is_login else COLOR_TEXT_MUTED
            txt_sub_login.color = COLOR_ACCENT if is_login else COLOR_TEXT_MUTED

            is_reg = modo_dueno == "REGISTER"
            btn_sub_reg.style.bgcolor = ft.Colors.with_opacity(0.18, COLOR_ACCENT) if is_reg else ft.Colors.TRANSPARENT
            btn_sub_reg.style.color = COLOR_ACCENT if is_reg else COLOR_TEXT_MUTED
            txt_sub_reg.color = COLOR_ACCENT if is_reg else COLOR_TEXT_MUTED

            sub_selector = ft.Container(
                bgcolor=COLOR_SURFACE,
                border_radius=ft.BorderRadius.all(12),
                padding=ft.Padding.all(4),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Row(
                    spacing=4,
                    controls=[
                        ft.Container(expand=True, content=btn_sub_login),
                        ft.Container(expand=True, content=btn_sub_reg),
                    ],
                ),
            )

            if modo_dueno == "LOGIN":
                form_content = ft.Column(
                    spacing=14,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        sub_selector,
                        ft.Container(height=4),
                        txt_login_email,
                        txt_login_pass,
                        ft.Container(height=6),
                        ft.Row([ft.Container(expand=True, content=btn_submit_dueno)]),
                    ],
                )
            else:
                form_content = ft.Column(
                    spacing=12,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        sub_selector,
                        ft.Container(height=4),
                        txt_reg_empresa,
                        txt_reg_rif,
                        txt_reg_direccion,
                        txt_reg_dueno,
                        txt_reg_email,
                        txt_reg_pass,
                        ft.Container(height=6),
                        ft.Row([ft.Container(expand=True, content=btn_reg_dueno)]),
                    ],
                )
        else:
            # Vista Empleado / Operador
            form_content = ft.Column(
                spacing=14,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        bgcolor=ft.Colors.with_opacity(0.10, COLOR_ACCENT),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.25, COLOR_ACCENT)),
                        border_radius=ft.BorderRadius.all(14),
                        padding=ft.Padding.all(12),
                        content=ft.Row(
                            spacing=10,
                            vertical_alignment=ft.CrossAxisAlignment.START,
                            controls=[
                                ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, color=COLOR_ACCENT, size=20),
                                ft.Column(
                                    expand=True,
                                    spacing=2,
                                    controls=[
                                        ft.Text("Ingreso Rápido de Operadores", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                                        ft.Text(
                                            "Ingresa el Código de Negocio (ej. ADIA-XXXX) de tu supervisor, tu nombre y tu PIN de 4 dígitos.",
                                            size=11,
                                            color=COLOR_TEXT_MUTED,
                                        ),
                                    ],
                                ),
                            ],
                        ),
                    ),
                    ft.Container(height=4),
                    txt_emp_codigo,
                    txt_emp_nombre,
                    txt_emp_pin,
                    ft.Container(height=8),
                    ft.Row([ft.Container(expand=True, content=btn_submit_empleado)]),
                ],
            )

        contenedor_formulario.content = form_content
        try:
            if hasattr(contenedor_formulario, "page") and contenedor_formulario.page:
                contenedor_formulario.update()
        except Exception:
            pass

    def seleccionar_rol(nuevo_rol: int):
        nonlocal rol_seleccionado
        rol_seleccionado = nuevo_rol

        # Actualizar estilo visual de los tabs superiores
        tab_dueno.bgcolor = ft.Colors.with_opacity(0.18, COLOR_ACCENT) if rol_seleccionado == 0 else COLOR_SURFACE
        tab_dueno.border = ft.Border.all(1.5, COLOR_ACCENT) if rol_seleccionado == 0 else ft.Border.all(1, COLOR_BORDER_SUBTLE)
        icono_dueno.color = COLOR_ACCENT if rol_seleccionado == 0 else COLOR_TEXT_MUTED
        texto_dueno.color = ft.Colors.WHITE if rol_seleccionado == 0 else COLOR_TEXT_MUTED
        texto_dueno.weight = ft.FontWeight.BOLD if rol_seleccionado == 0 else ft.FontWeight.NORMAL

        tab_empleado.bgcolor = ft.Colors.with_opacity(0.18, COLOR_ACCENT) if rol_seleccionado == 1 else COLOR_SURFACE
        tab_empleado.border = ft.Border.all(1.5, COLOR_ACCENT) if rol_seleccionado == 1 else ft.Border.all(1, COLOR_BORDER_SUBTLE)
        icono_empleado.color = COLOR_ACCENT if rol_seleccionado == 1 else COLOR_TEXT_MUTED
        texto_empleado.color = ft.Colors.WHITE if rol_seleccionado == 1 else COLOR_TEXT_MUTED
        texto_empleado.weight = ft.FontWeight.BOLD if rol_seleccionado == 1 else ft.FontWeight.NORMAL

        try:
            tab_dueno.update()
            tab_empleado.update()
        except Exception:
            pass
        actualizar_formulario()

    # Controles visuales Selector de Rol Superior (Adaptables a pantallas estrechas)
    icono_dueno = ft.Icon(ft.Icons.ADMIN_PANEL_SETTINGS_ROUNDED, color=COLOR_ACCENT, size=18)
    texto_dueno = ft.Text("Soy Dueño", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE, no_wrap=True)
    tab_dueno = ft.Container(
        expand=True,
        bgcolor=ft.Colors.with_opacity(0.18, COLOR_ACCENT),
        border=ft.Border.all(1.5, COLOR_ACCENT),
        border_radius=ft.BorderRadius.all(14),
        padding=ft.Padding.symmetric(vertical=10, horizontal=6),
        alignment=ft.Alignment(0, 0),
        ink=True,
        on_click=lambda _: seleccionar_rol(0),
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=6,
            controls=[icono_dueno, texto_dueno],
        ),
    )

    icono_empleado = ft.Icon(ft.Icons.POINT_OF_SALE_ROUNDED, color=COLOR_TEXT_MUTED, size=18)
    texto_empleado = ft.Text("Soy Operador", size=12, color=COLOR_TEXT_MUTED, no_wrap=True)
    tab_empleado = ft.Container(
        expand=True,
        bgcolor=COLOR_SURFACE,
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        border_radius=ft.BorderRadius.all(14),
        padding=ft.Padding.symmetric(vertical=10, horizontal=6),
        alignment=ft.Alignment(0, 0),
        ink=True,
        on_click=lambda _: seleccionar_rol(1),
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=6,
            controls=[icono_empleado, texto_empleado],
        ),
    )

    # Encabezado Futurista Obsidian Cyber-Cyan
    header_app = ft.Column(
        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        spacing=4,
        controls=[
            ft.Container(
                width=82,
                height=82,
                border_radius=ft.BorderRadius.all(41),
                gradient=gradiente_holo(),
                bgcolor=COLOR_SURFACE,
                border=ft.Border.all(1.5, ft.Colors.with_opacity(0.55, COLOR_ACCENT)),
                shadow=sombra_glow(COLOR_ACCENT, blur=22, opacity=0.25),
                alignment=ft.Alignment(0, 0),
                padding=ft.Padding.all(14),
                content=ft.Image(
                    src="isotipo.png",
                    width=52,
                    height=38,
                    fit=ft.BoxFit.CONTAIN,
                    filter_quality=ft.FilterQuality.HIGH,
                    anti_alias=True,
                ),
            ),
            ft.Container(height=6),
            ft.Text("ADIA", size=26, weight=ft.FontWeight.W_800, color=COLOR_TEXT_PRIMARY),
            ft.Text(
                "Finanzas, Facturación y Conciliación Inteligente",
                size=12,
                color=COLOR_TEXT_MUTED,
                text_align=ft.TextAlign.CENTER,
            ),
        ],
    )

    # Render inicial del formulario
    actualizar_formulario()

    tarjeta_auth = ft.Container(
        alignment=ft.Alignment(0, 0),
        content=ft.Column(
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=16,
            controls=[
                ft.Container(height=8),
                header_app,
                ft.Row(
                    spacing=8,
                    controls=[tab_dueno, tab_empleado],
                ),
                contenedor_formulario,
                ft.Container(height=24),
            ],
        ),
    )

    fila_responsiva = ft.ResponsiveRow(
        alignment=ft.MainAxisAlignment.CENTER,
        controls=[
            ft.Container(
                col={"xs": 12, "sm": 10, "md": 8, "lg": 6, "xl": 4},
                content=tarjeta_auth,
            )
        ],
    )

    return ft.Container(
        expand=True,
        bgcolor=COLOR_BG,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        alignment=ft.Alignment(0, 0),
        content=ft.ListView(
            expand=True,
            controls=[fila_responsiva],
        ),
    )

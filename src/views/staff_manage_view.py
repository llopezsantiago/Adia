# src/views/staff_manage_view.py
"""Vista independiente de Gestión de Personal y Código de Negocio para Adia Mobile.

Permite al Dueño de Negocio (Admin):
1. Ver y copiar su Código de Negocio (ej. ADIA-XXXX).
2. Regenerar el código cuando sea necesario.
3. Listar a todos los operadores vinculados.
4. Suspender o reactivar el acceso de un operador.
5. Eliminar operadores o agregarlos manualmente con PIN.
"""

import asyncio
import flet as ft
from src.core.session import SessionManager
from src.services.employee_service import (
    obtener_info_negocio,
    regenerar_codigo_vinculacion,
    listar_empleados,
    sincronizar_empleados_remotos_a_local,
    crear_empleado_manual,
    toggle_estado_empleado,
    eliminar_empleado,
)
import src.services.cloud_sync_service as cloud_sync
from src.utils.feedback import abrir_dialogo, mostrar_snackbar, cerrar_dialogo
from src.theme.colors import (
    COLOR_BG,
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_ACCENT,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_TEXT_MUTED,
    COLOR_ON_ACCENT,
    COLOR_BORDER,
    COLOR_BORDER_SUBTLE,
)


def crear_vista_gestion_personal(page: ft.Page, on_volver=None):
    """Crea la vista para administración de código y operadores."""

    sesion = SessionManager.obtener_sesion() or {}
    negocio_id = sesion.get("negocio_id", 1)
    info_neg = obtener_info_negocio(negocio_id) or {}
    codigo_actual = info_neg.get("codigo_vinculacion") or sesion.get("codigo_negocio", "ADIA-XXXX")

    # Controles visuales del Código
    txt_codigo_display = ft.Text(
        codigo_actual,
        size=26,
        weight=ft.FontWeight.BOLD,
        color=COLOR_ACCENT,
    )

    lista_operadores_columna = ft.Column(spacing=10)

    async def copiar_codigo(e):
        valor = str(txt_codigo_display.value or "").strip()
        if not valor:
            mostrar_snackbar(page, "⚠️ No hay código disponible para copiar", es_exito=False)
            return
        try:
            await ft.Clipboard().set(valor)
            mostrar_snackbar(page, f"✅ Código '{valor}' copiado al portapapeles", es_exito=True)
        except Exception:
            try:
                if hasattr(page, "set_clipboard"):
                    page.set_clipboard(valor)
                    mostrar_snackbar(page, f"✅ Código '{valor}' copiado al portapapeles", es_exito=True)
                    return
            except Exception:
                pass
            mostrar_snackbar(
                page,
                f"⚠️ No se pudo copiar automáticamente. Código: {valor}",
                es_exito=False,
            )

    def confirmar_regenerar_codigo(e):
        def ejecutar_regeneracion(ev):
            cerrar_dialogo(page, modal_confirm)
            ok, nuevo_c = regenerar_codigo_vinculacion(negocio_id)
            if ok:
                txt_codigo_display.value = nuevo_c
                txt_codigo_display.update()
                mostrar_snackbar(page, f"✅ Nuevo Código generado: {nuevo_c}", es_exito=True)
            else:
                mostrar_snackbar(page, nuevo_c, es_exito=False)

        modal_confirm = ft.AlertDialog(
            title=ft.Row(
                [
                    ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, color=COLOR_EXPENSE, size=24),
                    ft.Text("Regenerar Código"),
                ],
                spacing=8,
            ),
            content=ft.Text(
                "Al regenerar el código de negocio, el código anterior dejará de ser válido para vincular nuevo personal. "
                "Los operadores que ya estén vinculados mantendrán su acceso. ¿Deseas continuar?",
                size=13,
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_confirm)),
                ft.FilledButton(
                    "Regenerar",
                    style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                    on_click=ejecutar_regeneracion,
                ),
            ],
        )
        abrir_dialogo(page, modal_confirm)

    def modal_agregar_operador(e):
        input_nombre = ft.TextField(
            label="Nombre del Operador",
            hint_text="Ej. Marcos Martínez",
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
            text_align=ft.TextAlign.CENTER,
            dense=True,
            content_padding=14,
        )
        input_pin = ft.TextField(
            label="PIN (4 dígitos)",
            hint_text="••••",
            password=True,
            can_reveal_password=True,
            keyboard_type=ft.KeyboardType.NUMBER,
            max_length=4,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
            text_align=ft.TextAlign.CENTER,
            dense=True,
            content_padding=14,
        )

        def guardar_operador(ev):
            ok, msg, _ = crear_empleado_manual(negocio_id, input_nombre.value, input_pin.value)
            if ok:
                cerrar_dialogo(page, modal_op)
                mostrar_snackbar(page, msg, es_exito=True)
                cargar_operadores()
            else:
                mostrar_snackbar(page, msg, es_exito=False)

        modal_op = ft.AlertDialog(
            title=ft.Text("Nuevo Operador de Caja"),
            content=ft.Container(
                width=340,
                content=ft.Column(
                    [input_nombre, input_pin],
                    scroll=ft.ScrollMode.ADAPTIVE,
                    tight=True,
                    spacing=12,
                ),
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_op)),
                ft.FilledButton(
                    "Guardar Operador",
                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color=COLOR_ON_ACCENT),
                    on_click=guardar_operador,
                ),
            ],
        )
        abrir_dialogo(page, modal_op)

    def confirmar_eliminar_operador(emp_id: int, nombre_emp: str):
        def ejecutar_eliminacion(ev):
            cerrar_dialogo(page, modal_del)
            ok, msg = eliminar_empleado(emp_id)
            if ok:
                mostrar_snackbar(page, msg, es_exito=True)
                cargar_operadores()
            else:
                mostrar_snackbar(page, msg, es_exito=False)

        modal_del = ft.AlertDialog(
            title=ft.Row(
                [
                    ft.Icon(ft.Icons.DELETE_FOREVER_ROUNDED, color=COLOR_EXPENSE),
                    ft.Text("Eliminar Operador"),
                ],
                spacing=8,
            ),
            content=ft.Text(f"¿Estás seguro de que deseas eliminar permanentemente a '{nombre_emp}'?", size=13),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_del)),
                ft.FilledButton(
                    "Eliminar",
                    style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                    on_click=ejecutar_eliminacion,
                ),
            ],
        )
        abrir_dialogo(page, modal_del)

    def alternar_estado(emp_id: int, activo_actual: bool):
        ok, msg = toggle_estado_empleado(emp_id, activo_actual)
        if ok:
            mostrar_snackbar(page, msg, es_exito=True)
            cargar_operadores()
        else:
            mostrar_snackbar(page, msg, es_exito=False)

    def cargar_operadores():
        lista_operadores_columna.controls.clear()
        empleados = listar_empleados(negocio_id)

        if not empleados:
            lista_operadores_columna.controls.append(
                ft.Container(
                    bgcolor=COLOR_SURFACE,
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.all(24),
                    alignment=ft.Alignment(0, 0),
                    content=ft.Column(
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=8,
                        controls=[
                            ft.Icon(ft.Icons.PEOPLE_OUTLINE_ROUNDED, size=40, color=COLOR_TEXT_MUTED),
                            ft.Text("Sin operadores vinculados aún", size=13, weight=ft.FontWeight.W_600, color=ft.Colors.WHITE),
                            ft.Text(
                                "Comparte el Código de Negocio superior con tu personal para que se vinculen automáticamente desde su móvil.",
                                size=11,
                                color=COLOR_TEXT_MUTED,
                                text_align=ft.TextAlign.CENTER,
                            ),
                        ],
                    ),
                )
            )
        else:
            for emp in empleados:
                emp_id = emp["id"]
                nombre = emp["nombre"]
                activo = bool(emp.get("activo", 1))

                badge_color = COLOR_INCOME if activo else COLOR_EXPENSE
                badge_text = "ACTIVO" if activo else "SUSPENDIDO"

                tarjeta_emp = ft.Container(
                    bgcolor=COLOR_SURFACE,
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=10),
                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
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
                                        width=38,
                                        height=38,
                                        border_radius=ft.BorderRadius.all(10),
                                        bgcolor=ft.Colors.with_opacity(0.12, COLOR_ACCENT if activo else COLOR_TEXT_MUTED),
                                        alignment=ft.Alignment(0, 0),
                                        content=ft.Icon(
                                            ft.Icons.PERSON_ROUNDED if activo else ft.Icons.PERSON_OFF_ROUNDED,
                                            size=20,
                                            color=COLOR_ACCENT if activo else COLOR_TEXT_MUTED,
                                        ),
                                    ),
                                    ft.Column(
                                        spacing=2,
                                        expand=True,
                                        controls=[
                                            ft.Text(nombre, size=13, weight=ft.FontWeight.W_600, color=ft.Colors.WHITE),
                                            ft.Container(
                                                content=ft.Text(badge_text, size=9, weight=ft.FontWeight.BOLD, color=badge_color),
                                                bgcolor=ft.Colors.with_opacity(0.12, badge_color),
                                                padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                                                border_radius=ft.BorderRadius.all(4),
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            ft.Row(
                                spacing=4,
                                controls=[
                                    ft.IconButton(
                                        icon=ft.Icons.BLOCK_ROUNDED if activo else ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED,
                                        icon_color=COLOR_EXPENSE if activo else COLOR_INCOME,
                                        icon_size=18,
                                        tooltip="Suspender operador" if activo else "Reactivar operador",
                                        on_click=lambda _, i=emp_id, a=activo: alternar_estado(i, a),
                                    ),
                                    ft.IconButton(
                                        icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                                        icon_color=COLOR_TEXT_MUTED,
                                        icon_size=18,
                                        tooltip="Eliminar operador",
                                        on_click=lambda _, i=emp_id, n=nombre: confirmar_eliminar_operador(i, n),
                                    ),
                                ],
                            ),
                        ],
                    ),
                )
                lista_operadores_columna.controls.append(tarjeta_emp)

        try:
            lista_operadores_columna.update()
        except Exception:
            pass

    # Tarjeta del Código de Negocio
    tarjeta_codigo = ft.Container(
        bgcolor=COLOR_SURFACE_HIGH,
        border_radius=ft.BorderRadius.all(18),
        padding=ft.Padding.all(18),
        border=ft.Border.all(1.5, ft.Colors.with_opacity(0.35, COLOR_ACCENT)),
        content=ft.Column(
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=10,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=6,
                    controls=[
                        ft.Icon(ft.Icons.VIBRATION_ROUNDED, size=16, color=COLOR_ACCENT),
                        ft.Text(
                            "CÓDIGO DE VINCULACIÓN DE EQUIPO",
                            size=11,
                            weight=ft.FontWeight.BOLD,
                            color=COLOR_TEXT_MUTED,
                        ),
                    ],
                ),
                txt_codigo_display,
                ft.Text(
                    "Comparte este código con tus empleados para que puedan vincularse a la caja con su nombre y PIN.",
                    size=11,
                    color=COLOR_TEXT_MUTED,
                    text_align=ft.TextAlign.CENTER,
                ),
                ft.Container(height=4),
                ft.Row(
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=10,
                    controls=[
                        ft.FilledButton(
                            content=ft.Row(
                                [ft.Icon(ft.Icons.COPY_ROUNDED, size=16, color=COLOR_ON_ACCENT), ft.Text("Copiar Código", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT)],
                                spacing=6,
                            ),
                            style=ft.ButtonStyle(
                                bgcolor=COLOR_ACCENT,
                                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(10)),
                            ),
                            height=38,
                            on_click=copiar_codigo,
                        ),
                        ft.OutlinedButton(
                            content=ft.Row(
                                [ft.Icon(ft.Icons.REFRESH_ROUNDED, size=16, color=COLOR_TEXT_MUTED), ft.Text("Regenerar", size=12, color=COLOR_TEXT_MUTED)],
                                spacing=6,
                            ),
                            style=ft.ButtonStyle(
                                side=ft.BorderSide(1, COLOR_BORDER),
                                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(10)),
                            ),
                            height=38,
                            on_click=confirmar_regenerar_codigo,
                        ),
                    ],
                ),
            ],
        ),
    )

    # Barra superior con navegación de retorno hacia Empresa si se abrió como subvista
    btn_volver = None
    if on_volver:
        btn_volver = ft.IconButton(
            icon=ft.Icons.ARROW_BACK_IOS_NEW_ROUNDED,
            icon_color=COLOR_ACCENT,
            icon_size=18,
            tooltip="Volver a Empresa",
            on_click=lambda _: on_volver() if callable(on_volver) else None,
        )

    barra_superior = ft.Row(
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        controls=[
            ft.Row(
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    *([btn_volver] if btn_volver else []),
                    ft.Text("Equipo y Vinculación", size=16, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE),
                ],
            ),
            ft.IconButton(
                icon=ft.Icons.PERSON_ADD_ROUNDED,
                icon_color=COLOR_ACCENT,
                tooltip="Agregar Operador Manual",
                on_click=modal_agregar_operador,
            ),
        ],
    )

    # Cargar lista inicial local (0 ms)
    cargar_operadores()

    async def sincronizar_operadores_manual(e=None):
        btn_sync_ops.icon = ft.Icons.HOURGLASS_EMPTY
        try:
            btn_sync_ops.update()
        except Exception:
            pass
        try:
            if info_neg and info_neg.get("codigo_vinculacion"):
                await asyncio.to_thread(cloud_sync.sincronizar_negocio_cloud, info_neg)
            nuevos = await asyncio.to_thread(
                sincronizar_empleados_remotos_a_local, negocio_id, txt_codigo_display.value
            )
            cargar_operadores()
            if e is not None:
                if nuevos > 0:
                    mostrar_snackbar(page, f"✅ Se sincronizaron {nuevos} operador(es) desde la nube.", es_exito=True)
                else:
                    mostrar_snackbar(page, "✓ Lista de operadores sincronizada.", es_exito=True)
        except Exception as err_s:
            if e is not None:
                mostrar_snackbar(page, f"Aviso al sincronizar: {err_s}", es_exito=False)
        finally:
            btn_sync_ops.icon = ft.Icons.REFRESH_ROUNDED
            try:
                btn_sync_ops.update()
            except Exception:
                pass

    btn_sync_ops = ft.IconButton(
        icon=ft.Icons.REFRESH_ROUNDED,
        icon_size=18,
        icon_color=COLOR_ACCENT,
        tooltip="Sincronizar operadores vinculados en la nube",
        on_click=sincronizar_operadores_manual,
    )

    if page and hasattr(page, "run_task"):
        page.run_task(sincronizar_operadores_manual)

    return ft.Container(
        expand=True,
        bgcolor=COLOR_BG,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        content=ft.ListView(
            expand=True,
            spacing=16,
            controls=[
                barra_superior,
                tarjeta_codigo,
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Row(
                            spacing=4,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Text(
                                    "OPERADORES VINCULADOS",
                                    size=12,
                                    weight=ft.FontWeight.BOLD,
                                    color=COLOR_TEXT_MUTED,
                                ),
                                btn_sync_ops,
                            ],
                        ),
                        ft.TextButton(
                            "+ Agregar Operador",
                            style=ft.ButtonStyle(color=COLOR_ACCENT),
                            on_click=modal_agregar_operador,
                        ),
                    ],
                ),
                lista_operadores_columna,
                ft.Container(height=20),
            ],
        ),
    )

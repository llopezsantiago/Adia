# src/views/fx_treasury_component.py
"""Componente modular de Tesorería FX para Adia Mobile.

Permite consultar balances consolidados de cuentas (USD Efectivo, Zelle y Banco VES),
ejecutar operaciones de compra/venta de divisas de forma atómica y auditar el historial reciente.
"""

import asyncio
from datetime import datetime
import flet as ft
from src.database.database import limpiar_monto
from src.services.reconciliation_engine import ejecutar_conciliacion_completa
from src.services.treasury_service import (
    get_wallets_summary,
    validate_funds,
    register_fx_transaction,
    list_fx_transactions,
    sincronizar_tesoreria_desde_nube,
    InsufficientFundsError,
    InvalidOperationError,
)
from src.utils.bcv_module import obtener_tasas_bcv_cache
from src.utils.currency_input import formatear_monto_ve
from src.utils.feedback import mostrar_snackbar, mostrar_alerta
from src.theme.colors import (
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


def crear_componente_tesoreria_fx(page: ft.Page, on_cambio_balance=None) -> ft.Control:
    """Construye y retorna el control con la vista operativa de Tesorería FX."""

    borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(12))

    # Tasa inicial BCV
    tasa_usd_cache, _ = obtener_tasas_bcv_cache()
    tasa_inicial = tasa_usd_cache if tasa_usd_cache > 0 else 56.50

    # Estado mutable de la operación
    estado_fx = {
        "tipo_operacion": "BUY_USD",  # 'BUY_USD' o 'SELL_USD'
        "usd_wallet_id": "cash_usd",  # 'cash_usd' o 'digital_usd'
        "tasa": tasa_inicial,
        "monto_usd": 0.0,
        "monto_ves": 0.0,
        "fondos_validos": False,
    }

    # ==========================================
    # 1. TARJETAS DE SALDOS SUPERIORES (BILLETERAS)
    # ==========================================
    txt_bal_cash_usd = ft.Text(
        "$ 0,00", size=15, weight=ft.FontWeight.BOLD, color=COLOR_INCOME, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS
    )
    txt_bal_digital_usd = ft.Text(
        "$ 0,00", size=15, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS
    )
    txt_bal_bank_ves = ft.Text(
        "Bs. 0,00", size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.AMBER_400, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS
    )
    txt_bal_cash_ves = ft.Text(
        "Bs. 0,00", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.AMBER_300, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS
    )
    txt_equiv_bank_usd = ft.Text("≈ $ 0,00", size=11, color=COLOR_TEXT_MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)

    txt_total_usd_consolidado = ft.Text("$ 0,00", size=12, weight=ft.FontWeight.BOLD, color=COLOR_INCOME)
    txt_total_ves_consolidado = ft.Text("Bs. 0,00", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.AMBER_400)

    card_cash_ves = ft.Container(
        visible=False,
        bgcolor=COLOR_SURFACE,
        padding=ft.Padding.symmetric(horizontal=14, vertical=10),
        border_radius=ft.BorderRadius.all(14),
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        content=ft.Row(
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Container(
                    width=34,
                    height=34,
                    border_radius=ft.BorderRadius.all(10),
                    bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.AMBER_300),
                    alignment=ft.Alignment(0, 0),
                    content=ft.Icon(ft.Icons.LOCAL_ATM_ROUNDED, color=ft.Colors.AMBER_300, size=18),
                ),
                ft.Column(
                    spacing=1,
                    expand=True,
                    controls=[
                        ft.Text("Efectivo Bs. (Caja VES)", size=11, color=COLOR_TEXT_MUTED, weight=ft.FontWeight.W_500),
                        txt_bal_cash_ves,
                    ],
                ),
            ],
        ),
    )

    def refrescar_tarjetas_saldos(inicial: bool = False):
        try:
            resumen = get_wallets_summary()
            sal_cash = 0.0
            sal_dig = 0.0
            sal_ves = 0.0
            sal_cash_ves = 0.0

            for w in resumen:
                tipo = w.get("type")
                bal = float(w.get("balance", 0.0) or 0.0)
                if tipo == "cash_usd":
                    sal_cash = bal
                elif tipo == "digital_usd":
                    sal_dig = bal
                elif tipo == "bank_ves":
                    sal_ves = bal
                elif tipo == "cash_ves":
                    sal_cash_ves = bal

            txt_bal_cash_usd.value = f"$ {formatear_monto_ve(sal_cash)}"
            txt_bal_digital_usd.value = f"$ {formatear_monto_ve(sal_dig)}"
            txt_bal_bank_ves.value = f"Bs. {formatear_monto_ve(sal_ves)}"
            txt_bal_cash_ves.value = f"Bs. {formatear_monto_ve(sal_cash_ves)}"
            card_cash_ves.visible = sal_cash_ves > 0.005

            t_bcv, _ = obtener_tasas_bcv_cache()
            t_calc = t_bcv if t_bcv > 0 else 56.50
            equiv_usd = (sal_ves / t_calc) if t_calc > 0 else 0.0
            txt_equiv_bank_usd.value = f"≈ ${formatear_monto_ve(equiv_usd)} (@ {formatear_monto_ve(t_calc)})"

            txt_total_usd_consolidado.value = f"$ {formatear_monto_ve(resumen.total_usd)}"
            txt_total_ves_consolidado.value = f"Bs. {formatear_monto_ve(resumen.total_ves)}"

            if not inicial:
                try:
                    txt_bal_cash_usd.update()
                    txt_bal_digital_usd.update()
                    txt_bal_bank_ves.update()
                    card_cash_ves.update()
                    txt_equiv_bank_usd.update()
                    txt_total_usd_consolidado.update()
                    txt_total_ves_consolidado.update()
                except Exception:
                    pass
        except Exception as ex:
            print(f"⚠️ Error al refrescar saldos de tesorería: {ex}")

    def crear_tarjeta_billetera(titulo: str, txt_control: ft.Text, icono: str, color_ico: str):
        return ft.Container(
            expand=True,
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(14),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=4,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text(titulo, size=11, color=COLOR_TEXT_MUTED, weight=ft.FontWeight.W_500),
                            ft.Icon(icono, size=18, color=color_ico),
                        ],
                    ),
                    txt_control,
                ],
            ),
        )

    tarjetas_saldos_grid = ft.Column(
        spacing=8,
        controls=[
            ft.ResponsiveRow(
                spacing=8,
                run_spacing=8,
                controls=[
                    ft.Container(crear_tarjeta_billetera("Caja Efectivo USD", txt_bal_cash_usd, ft.Icons.PAYMENTS_ROUNDED, COLOR_INCOME), col={"xs": 6, "sm": 6}),
                    ft.Container(crear_tarjeta_billetera("Zelle / Digital", txt_bal_digital_usd, ft.Icons.ACCOUNT_BALANCE_WALLET_ROUNDED, COLOR_ACCENT), col={"xs": 6, "sm": 6}),
                ],
            ),
            ft.Container(
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.symmetric(horizontal=14, vertical=12),
                border_radius=ft.BorderRadius.all(14),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Row(
                    spacing=12,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Container(
                            width=38,
                            height=38,
                            border_radius=ft.BorderRadius.all(10),
                            bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.AMBER_400),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Icon(ft.Icons.ACCOUNT_BALANCE_ROUNDED, color=ft.Colors.AMBER_400, size=20),
                        ),
                        ft.Column(
                            spacing=2,
                            expand=True,
                            controls=[
                                ft.Text("Banco VES (Pago Móvil)", size=11, color=COLOR_TEXT_MUTED, weight=ft.FontWeight.W_500),
                                txt_bal_bank_ves,
                                txt_equiv_bank_usd,
                            ],
                        ),
                    ],
                ),
            ),
            card_cash_ves,
        ],
    )

    # ==========================================
    # 2. FORMULARIO DE OPERACIÓN CAMBIARIA (FX)
    # ==========================================
    txt_monto_usd = ft.TextField(
        label="Monto ($)",
        value="",
        hint_text="0.00",
        border=borde_campo,
        text_size=13,
        keyboard_type=ft.KeyboardType.NUMBER,
        bgcolor=COLOR_SURFACE_HIGH,
        col={"xs": 12, "sm": 6},
    )

    txt_tasa_cambio = ft.TextField(
        label="Tasa (VES/USD)",
        value=f"{tasa_inicial:.2f}",
        hint_text="56.50",
        border=borde_campo,
        text_size=13,
        keyboard_type=ft.KeyboardType.NUMBER,
        bgcolor=COLOR_SURFACE_HIGH,
        col={"xs": 12, "sm": 6},
    )

    dropdown_usd_wallet = ft.Dropdown(
        label="Billetera USD Receptora (Entrada $)",
        value="cash_usd",
        expand=True,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
        options=[
            ft.dropdown.Option(key="cash_usd", text="Caja Efectivo USD"),
            ft.dropdown.Option(key="digital_usd", text="Zelle / Digital USD"),
        ],
    )

    txt_referencia_fx = ft.TextField(
        label="Referencia (Opcional)",
        hint_text="Ej: Nro. Pago Móvil o recibo",
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
        col={"xs": 12},
    )

    txt_notas_fx = ft.TextField(
        label="Notas / Detalle",
        hint_text="Ej: Cambio a proveedor o cliente",
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
        col={"xs": 12},
    )

    txt_subtitulo_flujo = ft.Text(
        "🟢 Compra de Divisas: Entran Dólares a caja/Zelle y salen Bolívares del Banco VES.",
        size=11,
        color=COLOR_TEXT_MUTED,
    )

    txt_total_ves_resultado = ft.Text("Bs. 0.00", size=18, weight=ft.FontWeight.BOLD, color=COLOR_INCOME)

    banner_validacion = ft.Container(
        visible=False,
        bgcolor=ft.Colors.with_opacity(0.12, COLOR_EXPENSE),
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        border_radius=ft.BorderRadius.all(10),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.3, COLOR_EXPENSE)),
        content=ft.Row(
            spacing=8,
            controls=[
                ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, color=COLOR_EXPENSE, size=18),
                ft.Text("", size=11, color=COLOR_EXPENSE, expand=True),
            ],
        ),
    )

    btn_confirmar_fx = ft.FilledButton(
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=8,
            controls=[
                ft.Icon(ft.Icons.CURRENCY_EXCHANGE_ROUNDED, color=COLOR_ON_ACCENT, size=18),
                ft.Text("Registrar Operación FX", weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT, size=13),
            ],
        ),
        style=ft.ButtonStyle(bgcolor=COLOR_ACCENT),
        height=46,
        disabled=False,
    )

    # Validar disponibilidad en tiempo real
    def validar_y_recalcular(e=None):
        try:
            monto_usd_val = limpiar_monto(txt_monto_usd.value)
            tasa_val = limpiar_monto(txt_tasa_cambio.value)
        except Exception:
            monto_usd_val = 0.0
            tasa_val = tasa_inicial

        if tasa_val <= 0:
            tasa_val = tasa_inicial

        total_ves = round(monto_usd_val * tasa_val, 2)
        txt_total_ves_resultado.value = f"Bs. {total_ves:,.2f}"

        estado_fx["monto_usd"] = monto_usd_val
        estado_fx["tasa"] = tasa_val
        estado_fx["monto_ves"] = total_ves

        # Validación de fondos
        op_tipo = estado_fx["tipo_operacion"]
        usd_wid = dropdown_usd_wallet.value or "cash_usd"

        if monto_usd_val <= 0:
            banner_validacion.visible = False
            btn_confirmar_fx.disabled = False
            estado_fx["fondos_validos"] = False
        else:
            if op_tipo == "SELL_USD":
                # Salen USD de usd_wid
                tiene_fondos, mensaje = validate_funds(usd_wid, monto_usd_val)
                if not tiene_fondos:
                    banner_validacion.visible = True
                    banner_validacion.content.controls[1].value = mensaje
                    btn_confirmar_fx.disabled = True
                    estado_fx["fondos_validos"] = False
                else:
                    banner_validacion.visible = False
                    btn_confirmar_fx.disabled = False
                    estado_fx["fondos_validos"] = True
            else:  # BUY_USD
                # Salen VES de bank_ves
                tiene_fondos, mensaje = validate_funds("bank_ves", total_ves)
                if not tiene_fondos:
                    banner_validacion.visible = True
                    banner_validacion.content.controls[1].value = mensaje
                    btn_confirmar_fx.disabled = True
                    estado_fx["fondos_validos"] = False
                else:
                    banner_validacion.visible = False
                    btn_confirmar_fx.disabled = False
                    estado_fx["fondos_validos"] = True

        try:
            txt_total_ves_resultado.update()
            banner_validacion.update()
            btn_confirmar_fx.update()
        except Exception:
            pass

    txt_monto_usd.on_change = validar_y_recalcular
    txt_tasa_cambio.on_change = validar_y_recalcular
    dropdown_usd_wallet.on_select = validar_y_recalcular

    # Botones de selección de operación (Compra vs Venta)
    btn_op_compra = ft.Container(
        expand=True,
        bgcolor=COLOR_INCOME,
        padding=ft.Padding.symmetric(vertical=10),
        border_radius=ft.BorderRadius.all(12),
        alignment=ft.Alignment(0, 0),
        ink=True,
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=6,
            controls=[
                ft.Icon(ft.Icons.ARROW_DOWNWARD_ROUNDED, color=COLOR_ON_ACCENT, size=18),
                ft.Text("Compra USD", color=COLOR_ON_ACCENT, weight=ft.FontWeight.BOLD, size=12),
            ],
        ),
    )

    btn_op_venta = ft.Container(
        expand=True,
        bgcolor=COLOR_SURFACE_HIGH,
        padding=ft.Padding.symmetric(vertical=10),
        border_radius=ft.BorderRadius.all(12),
        alignment=ft.Alignment(0, 0),
        ink=True,
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=6,
            controls=[
                ft.Icon(ft.Icons.ARROW_UPWARD_ROUNDED, color=COLOR_TEXT_MUTED, size=18),
                ft.Text("Venta USD", color=COLOR_TEXT_MUTED, weight=ft.FontWeight.NORMAL, size=12),
            ],
        ),
    )

    def cambiar_tipo_operacion(nuevo_tipo: str):
        estado_fx["tipo_operacion"] = nuevo_tipo
        if nuevo_tipo == "BUY_USD":
            btn_op_compra.bgcolor = COLOR_INCOME
            btn_op_compra.content.controls[0].color = COLOR_ON_ACCENT
            btn_op_compra.content.controls[1].color = COLOR_ON_ACCENT
            btn_op_compra.content.controls[1].weight = ft.FontWeight.BOLD

            btn_op_venta.bgcolor = COLOR_SURFACE_HIGH
            btn_op_venta.content.controls[0].color = COLOR_TEXT_MUTED
            btn_op_venta.content.controls[1].color = COLOR_TEXT_MUTED
            btn_op_venta.content.controls[1].weight = ft.FontWeight.NORMAL

            txt_subtitulo_flujo.value = "🟢 Compra de Divisas: Entran Dólares a caja/Zelle y salen Bolívares del Banco VES."
            dropdown_usd_wallet.label = "Billetera USD Receptora (Entrada $)"
        else:  # SELL_USD
            btn_op_venta.bgcolor = COLOR_ACCENT
            btn_op_venta.content.controls[0].color = COLOR_ON_ACCENT
            btn_op_venta.content.controls[1].color = COLOR_ON_ACCENT
            btn_op_venta.content.controls[1].weight = ft.FontWeight.BOLD

            btn_op_compra.bgcolor = COLOR_SURFACE_HIGH
            btn_op_compra.content.controls[0].color = COLOR_TEXT_MUTED
            btn_op_compra.content.controls[1].color = COLOR_TEXT_MUTED
            btn_op_compra.content.controls[1].weight = ft.FontWeight.NORMAL

            txt_subtitulo_flujo.value = "🔵 Venta de Divisas: Salen Dólares de caja/Zelle y entran Bolívares al Banco VES."
            dropdown_usd_wallet.label = "Billetera USD de Origen (Salida $)"

        validar_y_recalcular()
        try:
            btn_op_compra.update()
            btn_op_venta.update()
            txt_subtitulo_flujo.update()
            dropdown_usd_wallet.update()
        except Exception:
            pass

    btn_op_compra.on_click = lambda _: cambiar_tipo_operacion("BUY_USD")
    btn_op_venta.on_click = lambda _: cambiar_tipo_operacion("SELL_USD")

    # ==========================================
    # 3. HISTORIAL RECIENTE DE OPERACIONES FX
    # ==========================================
    lista_historial_fx = ft.Column(spacing=8)

    def refrescar_historial_fx(inicial: bool = False):
        lista_historial_fx.controls.clear()
        try:
            transacciones = list_fx_transactions(limit=10)
            if not transacciones:
                lista_historial_fx.controls.append(
                    ft.Container(
                        bgcolor=COLOR_SURFACE,
                        padding=ft.Padding.all(16),
                        border_radius=ft.BorderRadius.all(12),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Text(
                            "No hay operaciones cambiarias registradas aún.",
                            size=12,
                            color=COLOR_TEXT_MUTED,
                        ),
                    )
                )
            else:
                for tx in transacciones:
                    es_compra = tx.get("operation_type") == "BUY_USD"
                    color_op = COLOR_INCOME if es_compra else COLOR_ACCENT
                    etiqueta_op = "COMPRA USD" if es_compra else "VENTA USD"

                    usd_fmt = float(tx.get("usd_amount", 0.0) or 0.0)
                    ves_fmt = float(tx.get("ves_amount", 0.0) or 0.0)
                    tasa_fmt = float(tx.get("exchange_rate", 0.0) or 0.0)
                    origen_nom = tx.get("source_wallet_name") or "Origen"
                    destino_nom = tx.get("target_wallet_name") or "Destino"
                    fecha_raw = tx.get("created_at") or ""
                    try:
                        fecha_corta = fecha_raw[:16].replace("T", " ")
                    except Exception:
                        fecha_corta = fecha_raw

                    nota = tx.get("notes") or tx.get("reference_pago_movil") or ""

                    fila_nota = []
                    if nota:
                        fila_nota = [
                            ft.Text(
                                f"Nota: {nota}",
                                size=10,
                                color=COLOR_TEXT_MUTED,
                                italic=True,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            )
                        ]

                    card_tx = ft.Container(
                        bgcolor=COLOR_SURFACE,
                        padding=ft.Padding.all(12),
                        border_radius=ft.BorderRadius.all(12),
                        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                        content=ft.Column(
                            spacing=4,
                            controls=[
                                ft.Row(
                                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    controls=[
                                        ft.Container(
                                            content=ft.Text(
                                                etiqueta_op,
                                                size=9,
                                                weight=ft.FontWeight.BOLD,
                                                color=color_op,
                                            ),
                                            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                                            border_radius=ft.BorderRadius.all(4),
                                            bgcolor=ft.Colors.with_opacity(0.12, color_op),
                                        ),
                                        ft.Text(fecha_corta, size=10, color=COLOR_TEXT_MUTED),
                                    ],
                                ),
                                ft.Row(
                                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    spacing=8,
                                    controls=[
                                        ft.Text(f"${formatear_monto_ve(usd_fmt)}", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE),
                                        ft.Text(
                                            f"Bs. {formatear_monto_ve(ves_fmt)}",
                                            size=13,
                                            weight=ft.FontWeight.BOLD,
                                            color=COLOR_TEXT_MUTED,
                                            max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                    ],
                                ),
                                ft.Row(
                                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    spacing=8,
                                    controls=[
                                        ft.Text(f"Tasa: Bs. {formatear_monto_ve(tasa_fmt)}", size=10, color=COLOR_TEXT_MUTED, no_wrap=True),
                                        ft.Text(
                                            f"{origen_nom} ➔ {destino_nom}",
                                            size=10,
                                            color=COLOR_ACCENT,
                                            expand=True,
                                            text_align=ft.TextAlign.RIGHT,
                                            max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                    ],
                                ),
                                *fila_nota,
                            ],
                        ),
                    )
                    lista_historial_fx.controls.append(card_tx)

            if not inicial:
                try:
                    lista_historial_fx.update()
                except Exception:
                    pass
        except Exception as ex:
            print(f"⚠️ Error al refrescar historial FX: {ex}")

    # ==========================================
    # 4. EJECUTAR REGISTRO DE TRANSACCIÓN FX
    # ==========================================
    async def ejecutar_operacion_fx(e):
        op_tipo = estado_fx["tipo_operacion"]
        usd_wid = dropdown_usd_wallet.value or "cash_usd"
        monto_usd_val = limpiar_monto(txt_monto_usd.value)
        tasa_val = limpiar_monto(txt_tasa_cambio.value)
        ref_pm = str(txt_referencia_fx.value or "").strip() or None
        notas = str(txt_notas_fx.value or "").strip() or None

        if monto_usd_val <= 0:
            mostrar_snackbar(page, "⚠️ Ingrese un monto en USD mayor a cero.", es_exito=False)
            return

        if tasa_val <= 0:
            mostrar_snackbar(page, "⚠️ Ingrese una tasa de cambio válida.", es_exito=False)
            return

        # Definir billetera origen y destino según el tipo de cambio
        if op_tipo == "BUY_USD":
            # Compra: Se pagan VES (origen) y se reciben USD (destino)
            src_id = "bank_ves"
            tgt_id = usd_wid  # 'cash_usd' o 'digital_usd'
        else:  # SELL_USD
            # Venta: Se entregan USD (origen) y se reciben VES (destino)
            src_id = usd_wid  # 'cash_usd' o 'digital_usd'
            tgt_id = "bank_ves"

        try:
            btn_confirmar_fx.disabled = True
            try:
                btn_confirmar_fx.update()
            except Exception:
                pass

            await asyncio.to_thread(
                register_fx_transaction,
                operation_type=op_tipo,
                usd_amount=monto_usd_val,
                exchange_rate=tasa_val,
                source_wallet_id=src_id,
                target_wallet_id=tgt_id,
                notes=notas,
                reference_pago_movil=ref_pm,
            )

            if ref_pm:
                try:
                    await asyncio.to_thread(ejecutar_conciliacion_completa)
                except Exception:
                    pass

            # Refrescar balances y lista
            refrescar_tarjetas_saldos()
            refrescar_historial_fx()

            # Limpiar entradas
            txt_monto_usd.value = ""
            txt_referencia_fx.value = ""
            txt_notas_fx.value = ""
            txt_total_ves_resultado.value = "Bs. 0.00"
            banner_validacion.visible = False

            if on_cambio_balance:
                try:
                    on_cambio_balance()
                except Exception:
                    pass

            desc_tipo = "Compra de Divisas" if op_tipo == "BUY_USD" else "Venta de Divisas"
            mostrar_snackbar(
                page,
                f"✅ {desc_tipo} registrada con éxito (${monto_usd_val:,.2f} @ Bs. {tasa_val:,.2f}).",
                es_exito=True,
            )

            try:
                txt_monto_usd.update()
                txt_referencia_fx.update()
                txt_notas_fx.update()
                txt_total_ves_resultado.update()
                banner_validacion.update()
                page.update()
            except Exception:
                pass

        except InsufficientFundsError as ex_fondos:
            mostrar_snackbar(page, f"⚠️ {ex_fondos}", es_exito=False)
        except Exception as ex_gen:
            mostrar_snackbar(page, f"Error al procesar operación: {ex_gen}", es_exito=False)
        finally:
            btn_confirmar_fx.disabled = False
            try:
                btn_confirmar_fx.update()
            except Exception:
                pass

    btn_confirmar_fx.on_click = ejecutar_operacion_fx

    # Cargar datos iniciales sin llamadas prematuras a .update() antes de montar en page
    refrescar_tarjetas_saldos(inicial=True)
    refrescar_historial_fx(inicial=True)

    async def _sincronizar_nube_y_refrescar():
        ok_sync = await asyncio.to_thread(sincronizar_tesoreria_desde_nube, 30)
        if ok_sync:
            refrescar_tarjetas_saldos()
            refrescar_historial_fx()
            validar_y_recalcular()

    if page and hasattr(page, "run_task"):
        page.run_task(_sincronizar_nube_y_refrescar)

    # ==========================================
    # 5. CONTENEDOR PRINCIPAL SCROLLABLE
    # ==========================================
    contenido = ft.ListView(
        expand=True,
        spacing=16,
        padding=ft.Padding.only(top=16, left=16, right=16, bottom=24),
        controls=[
            # A. Tarjetas de Saldos con espaciado seguro superior
            ft.Container(
                content=ft.Column(
                    spacing=8,
                    controls=[
                        ft.Text("ARQUEO DE SALDOS Y BILLETERAS", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                        tarjetas_saldos_grid,
                    ],
                ),
                margin=ft.Margin.only(top=6, bottom=4),
            ),

            # B. Selector Operación Cambiaria
            ft.Text("OPERACIÓN CAMBIARIA (COMPRA / VENTA)", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
            ft.Row(spacing=8, controls=[btn_op_compra, btn_op_venta]),
            txt_subtitulo_flujo,

            # C. Formulario
            ft.ResponsiveRow([txt_monto_usd, txt_tasa_cambio], spacing=10, run_spacing=16),
            ft.Row([dropdown_usd_wallet]),

            # D. Total Calculado en Bolívares
            ft.Container(
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.symmetric(horizontal=14, vertical=10),
                border_radius=ft.BorderRadius.all(12),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Column(
                            spacing=1,
                            controls=[
                                ft.Text("Total en Bolívares", size=11, color=COLOR_TEXT_MUTED),
                                ft.Text("(Monto USD × Tasa)", size=9, color=COLOR_TEXT_MUTED),
                            ],
                        ),
                        txt_total_ves_resultado,
                    ],
                ),
            ),

            # E. Campos Opcionales y Validación (apilados verticalmente para evitar desbordes)
            ft.ResponsiveRow([txt_referencia_fx, txt_notas_fx], spacing=10, run_spacing=16),
            banner_validacion,

            # F. Botón de Acción
            btn_confirmar_fx,

            ft.Divider(color=COLOR_BORDER_SUBTLE, height=14),

            # G. Historial Reciente
            ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                controls=[
                    ft.Text("ÚLTIMAS OPERACIONES FX", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                    ft.TextButton(
                        "Actualizar",
                        icon=ft.Icons.REFRESH,
                        on_click=lambda _: (
                            page.run_task(_sincronizar_nube_y_refrescar)
                            if (page and hasattr(page, "run_task"))
                            else (refrescar_tarjetas_saldos(), refrescar_historial_fx())
                        ),
                    ),
                ],
            ),
            lista_historial_fx,
            ft.Container(height=36),
        ],
    )

    return contenido

import asyncio
import gc
import os
import flet as ft
from src.database.database import (
    limpiar_monto,
    obtener_balance_bancario_y_comisiones,
    obtener_detalles_conciliacion_todos,
)
from src.services.bank_parser import parsear_extracto_bancario
from src.services.reconciliation_engine import (
    ejecutar_conciliacion_completa,
    reintentar_matching_individual,
)
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_BG,
    COLOR_BORDER,
    COLOR_BORDER_SUBTLE,
    COLOR_EXPENSE,
    COLOR_INCOME,
    COLOR_ON_ACCENT,
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_TEXT_MUTED,
)
from src.utils.currency_input import formatear_monto_ve
from src.utils.feedback import abrir_dialogo, cerrar_dialogo, mostrar_snackbar


def crear_vista_conciliacion(
    page: ft.Page, file_picker: ft.FilePicker = None, ir_a_pestana=None
):
  borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(12))

  tab_activa = {"index": 0}
  datos_cache = {"conciliados": [], "no_acreditados": [], "abonos_huerfanos": []}

  progreso = ft.ProgressBar(
      visible=False, color=COLOR_ACCENT, bgcolor=COLOR_SURFACE
  )
  lbl_estado = ft.Text(
      "Seleccione o cargue un extracto bancario oficial para auditar",
      size=12,
      color=COLOR_TEXT_MUTED,
      text_align=ft.TextAlign.CENTER,
  )

  dropdown_banco = ft.Dropdown(
      label="Banco del Extracto",
      value="Autodetectar",
      expand=True,
      border=borde_campo,
      text_size=13,
      bgcolor=COLOR_SURFACE_HIGH,
      options=[
          ft.dropdown.Option("Autodetectar"),
          ft.dropdown.Option("Banco de Venezuela"),
          ft.dropdown.Option("Banco Mercantil"),
          ft.dropdown.Option("Banesco"),
          ft.dropdown.Option("BBVA Banco Provincial"),
          ft.dropdown.Option("BNC"),
      ],
  )

  # --- TARJETA DE AUDITORÍA Y SALDO REAL CERTIFICADO ---
  lbl_saldo_real_banco = ft.Text(
      "Bs. 0.00", size=18, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT
  )
  lbl_total_comisiones = ft.Text(
      "Bs. 0.00", size=13, weight=ft.FontWeight.BOLD, color=COLOR_EXPENSE
  )
  lbl_total_creditos = ft.Text(
      "Bs. 0.00", size=13, weight=ft.FontWeight.BOLD, color=COLOR_INCOME
  )
  lbl_cuadre_estado = ft.Text(
      "Esperando extracto...",
      size=11,
      color=COLOR_TEXT_MUTED,
      weight=ft.FontWeight.W_500,
      no_wrap=True,
  )

  card_balance_bancario = ft.Container(
      bgcolor=COLOR_SURFACE_HIGH,
      border=ft.Border.all(1, COLOR_BORDER),
      border_radius=ft.BorderRadius.all(16),
      padding=ft.Padding.all(16),
      content=ft.Column(
          spacing=10,
          controls=[
              ft.Row(
                  alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                  spacing=8,
                  controls=[
                      ft.Row(
                          [
                              ft.Icon(
                                  ft.Icons.ACCOUNT_BALANCE_WALLET_ROUNDED,
                                  color=COLOR_ACCENT,
                                  size=22,
                              ),
                              ft.Text(
                                  "Saldo Real en Banco",
                                  size=13,
                                  weight=ft.FontWeight.BOLD,
                                  expand=True,
                              ),
                          ],
                          spacing=8,
                          expand=True,
                      ),
                      lbl_cuadre_estado,
                  ],
              ),
              lbl_saldo_real_banco,
              ft.Divider(color=COLOR_BORDER_SUBTLE, height=1),
              ft.Column(
                  spacing=8,
                  controls=[
                      ft.Row(
                          alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                          controls=[
                              ft.Text(
                                  "Comisiones:",
                                  size=11,
                                  color=COLOR_TEXT_MUTED,
                              ),
                              lbl_total_comisiones,
                          ],
                      ),
                      ft.Row(
                          alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                          controls=[
                              ft.Text(
                                  "Abonos Banco:",
                                  size=11,
                                  color=COLOR_TEXT_MUTED,
                              ),
                              lbl_total_creditos,
                          ],
                      ),
                  ],
              ),
          ],
      ),
  )

  # KPI Cards
  lbl_kpi_conciliados = ft.Text(
      "Bs. 0.00",
      size=12,
      weight=ft.FontWeight.BOLD,
      color=COLOR_INCOME,
      max_lines=1,
      overflow=ft.TextOverflow.ELLIPSIS,
  )
  lbl_kpi_no_acred = ft.Text(
      "Bs. 0.00",
      size=12,
      weight=ft.FontWeight.BOLD,
      color=COLOR_EXPENSE,
      max_lines=1,
      overflow=ft.TextOverflow.ELLIPSIS,
  )
  lbl_kpi_huerfanos = ft.Text(
      "Bs. 0.00",
      size=12,
      weight=ft.FontWeight.BOLD,
      color=COLOR_ACCENT,
      max_lines=1,
      overflow=ft.TextOverflow.ELLIPSIS,
  )

  def crear_kpi_mini(titulo, txt_monto, color_badge):
    return ft.Container(
        col={"xs": 4, "sm": 4},
        bgcolor=COLOR_SURFACE,
        border_radius=ft.BorderRadius.all(12),
        padding=ft.Padding.symmetric(horizontal=6, vertical=10),
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        content=ft.Column(
            spacing=3,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Text(
                    titulo,
                    size=10,
                    color=COLOR_TEXT_MUTED,
                    no_wrap=True,
                    text_align=ft.TextAlign.CENTER,
                ),
                txt_monto,
            ],
        ),
    )

  columna_lista = ft.Column(spacing=10)

  btn_tab_0 = ft.Container(
      expand=1,
      padding=ft.Padding.symmetric(vertical=8),
      border_radius=ft.BorderRadius.all(10),
      bgcolor=COLOR_ACCENT,
      alignment=ft.Alignment(0, 0),
      ink=True,
      content=ft.Text(
          "Conciliados (0)", size=11, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT
      ),
  )
  btn_tab_1 = ft.Container(
      expand=1,
      padding=ft.Padding.symmetric(vertical=8),
      border_radius=ft.BorderRadius.all(10),
      bgcolor=COLOR_SURFACE,
      alignment=ft.Alignment(0, 0),
      ink=True,
      content=ft.Text(
          "Sin Acreditar (0)",
          size=11,
          weight=ft.FontWeight.BOLD,
          color=COLOR_TEXT_MUTED,
      ),
  )
  btn_tab_2 = ft.Container(
      expand=1,
      padding=ft.Padding.symmetric(vertical=8),
      border_radius=ft.BorderRadius.all(10),
      bgcolor=COLOR_SURFACE,
      alignment=ft.Alignment(0, 0),
      ink=True,
      content=ft.Text(
          "Abonos Banco (0)",
          size=11,
          weight=ft.FontWeight.BOLD,
          color=COLOR_TEXT_MUTED,
      ),
  )

  def abrir_dialogo_correccion_referencia(transaccion):
    t_id = transaccion.get("id")
    ref_actual = str(transaccion.get("referencia", ""))
    monto_bs = limpiar_monto(transaccion.get("monto_bs", 0))

    txt_nueva_ref = ft.TextField(
        label="Referencia Corregida",
        value=ref_actual,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
    )
    prog_diag = ft.ProgressBar(visible=False, color=COLOR_ACCENT)

    async def ejecutar_reintento(ev):
      nueva_ref = txt_nueva_ref.value.strip()
      if not nueva_ref:
        mostrar_snackbar(
            page, "⚠️ Ingrese una referencia válida.", es_exito=False
        )
        return

      prog_diag.visible = True
      btn_guardar_ref.disabled = True
      page.update()

      exito, msg, _ = await asyncio.to_thread(
          reintentar_matching_individual, t_id, nueva_ref
      )
      prog_diag.visible = False
      btn_guardar_ref.disabled = False
      cerrar_dialogo(page, dlg_editar)
      mostrar_snackbar(page, msg, es_exito=exito)
      await recargar_datos_asincronos()

    btn_guardar_ref = ft.FilledButton(
        "Reintentar Match",
        style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color=COLOR_ON_ACCENT),
        on_click=ejecutar_reintento,
    )

    dlg_editar = ft.AlertDialog(
        bgcolor=COLOR_BG,
        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
        title=ft.Text(
            "Corregir Referencia OCR", size=15, weight=ft.FontWeight.BOLD
        ),
        content=ft.Column(
            tight=True,
            spacing=8,
            controls=[
                ft.Text(
                    f"Comprobante por Bs. {formatear_monto_ve(monto_bs)}.\nSi el OCR leyó"
                    " números truncados, ingresa la secuencia completa para"
                    " cotejar en banco:",
                    size=12,
                    color=COLOR_TEXT_MUTED,
                ),
                txt_nueva_ref,
                prog_diag,
            ],
        ),
        actions=[
            ft.TextButton(
                "Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_editar)
            ),
            btn_guardar_ref,
        ],
    )
    abrir_dialogo(page, dlg_editar)

  def renderizar_lista_actual(inicial: bool = False):
    idx = tab_activa["index"]
    items = []

    if idx == 0:
      lista = datos_cache.get("conciliados", [])
      if not lista:
        columna_lista.controls = [
            ft.Container(
                content=ft.Text(
                    "No hay comprobantes conciliados aún.",
                    size=12,
                    color=COLOR_TEXT_MUTED,
                ),
                padding=ft.Padding.symmetric(vertical=20),
            )
        ]
      else:
        for t in lista:
          b_ref = t.get("b_ref") or "Coincidencia"
          es_egr = str(t.get("tipo", "Ingreso")).lower() == "egreso"
          pref_m = "-" if es_egr else "+"
          items.append(
              ft.Container(
                  bgcolor=COLOR_SURFACE,
                  border_radius=ft.BorderRadius.all(12),
                  padding=ft.Padding.all(12),
                  border=ft.Border.all(
                      1, ft.Colors.with_opacity(0.3, COLOR_INCOME)
                  ),
                  content=ft.Column(
                      spacing=4,
                      controls=[
                          ft.Row(
                              alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                              spacing=8,
                              controls=[
                                  ft.Text(
                                      f"Ref #{t.get('referencia')}",
                                      size=13,
                                      weight=ft.FontWeight.BOLD,
                                      expand=True,
                                  ),
                                  ft.Text(
                                      f"{pref_m}Bs. {limpiar_monto(t.get('monto_bs')):,.2f}",
                                      size=13,
                                      weight=ft.FontWeight.BOLD,
                                      color=COLOR_EXPENSE if es_egr else COLOR_INCOME,
                                      no_wrap=True,
                                  ),
                              ],
                          ),
                          ft.Text(
                              f"{t.get('fecha')} · {t.get('banco') or 'Banco'}",
                              size=11,
                              color=COLOR_TEXT_MUTED,
                          ),
                          ft.Text(
                              f"✓ Acreditado en extracto (Ref Banco: {b_ref})",
                              size=11,
                              color=COLOR_INCOME,
                          ),
                      ],
                  ),
              )
          )
        columna_lista.controls = items

    elif idx == 1:
      lista = datos_cache.get("no_acreditados", [])
      if not lista:
        columna_lista.controls = [
            ft.Container(
                content=ft.Text(
                    "✓ Todo acreditado en banco.", size=12, color=COLOR_INCOME
                ),
                padding=ft.Padding.symmetric(vertical=20),
            )
        ]
      else:
        for t in lista:
          es_egr = str(t.get("tipo", "Ingreso")).lower() == "egreso"
          pref_m = "-" if es_egr else ""
          items.append(
              ft.Container(
                  bgcolor=COLOR_SURFACE,
                  border_radius=ft.BorderRadius.all(12),
                  padding=ft.Padding.all(12),
                  border=ft.Border.all(
                      1, ft.Colors.with_opacity(0.35, COLOR_EXPENSE)
                  ),
                  ink=True,
                  on_click=lambda _, item=t: (
                      abrir_dialogo_correccion_referencia(item)
                  ),
                  content=ft.Column(
                      spacing=4,
                      controls=[
                          ft.Row(
                              alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                              spacing=8,
                              controls=[
                                  ft.Text(
                                      f"Ref #{t.get('referencia')}",
                                      size=13,
                                      weight=ft.FontWeight.BOLD,
                                      expand=True,
                                  ),
                                  ft.Text(
                                      f"{pref_m}Bs. {limpiar_monto(t.get('monto_bs')):,.2f}",
                                      size=13,
                                      weight=ft.FontWeight.BOLD,
                                      color=COLOR_EXPENSE,
                                      no_wrap=True,
                                  ),
                              ],
                          ),
                          ft.Text(
                              f"{t.get('fecha')} · {t.get('origen') or t.get('banco') or 'Cliente'}",
                              size=11,
                              color=COLOR_TEXT_MUTED,
                          ),
                          ft.Text(
                              "⚠️ No aparece en extracto · Toque para corregir",
                              size=11,
                              color="#FDA4AF",
                          ),
                      ],
                  ),
              )
          )
        columna_lista.controls = items

    elif idx == 2:
      lista = datos_cache.get("abonos_huerfanos", [])
      if not lista:
        columna_lista.controls = [
            ft.Container(
                content=ft.Text(
                    "No hay abonos bancarios sin comprobante.",
                    size=12,
                    color=COLOR_TEXT_MUTED,
                ),
                padding=ft.Padding.symmetric(vertical=20),
            )
        ]
      else:
        for b in lista:
          items.append(
              ft.Container(
                  bgcolor=COLOR_SURFACE,
                  border_radius=ft.BorderRadius.all(12),
                  padding=ft.Padding.all(12),
                  border=ft.Border.all(
                      1, ft.Colors.with_opacity(0.3, COLOR_ACCENT)
                  ),
                  content=ft.Column(
                      spacing=4,
                      controls=[
                          ft.Row(
                              alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                              spacing=8,
                              controls=[
                                  ft.Text(
                                      f"Ref Banco #{b.get('referencia')}",
                                      size=13,
                                      weight=ft.FontWeight.BOLD,
                                      expand=True,
                                  ),
                                  ft.Text(
                                      f"+Bs. {limpiar_monto(b.get('monto_bs')):,.2f}",
                                      size=13,
                                      weight=ft.FontWeight.BOLD,
                                      color=COLOR_ACCENT,
                                      no_wrap=True,
                                  ),
                              ],
                          ),
                          ft.Text(
                              f"{b.get('fecha')} · {b.get('descripcion') or 'Abono bancario sin comprobante'}",
                              size=11,
                              color=COLOR_TEXT_MUTED,
                          ),
                      ],
                  ),
              )
          )
        columna_lista.controls = items

    if not inicial:
      try:
        columna_lista.update()
      except Exception:
        pass

  def cambiar_tab(indice: int):
    tab_activa["index"] = indice
    btn_tab_0.bgcolor = COLOR_ACCENT if indice == 0 else COLOR_SURFACE
    btn_tab_0.content.color = COLOR_ON_ACCENT if indice == 0 else COLOR_TEXT_MUTED
    btn_tab_1.bgcolor = COLOR_ACCENT if indice == 1 else COLOR_SURFACE
    btn_tab_1.content.color = COLOR_ON_ACCENT if indice == 1 else COLOR_TEXT_MUTED
    btn_tab_2.bgcolor = COLOR_ACCENT if indice == 2 else COLOR_SURFACE
    btn_tab_2.content.color = COLOR_ON_ACCENT if indice == 2 else COLOR_TEXT_MUTED

    renderizar_lista_actual()
    try:
      btn_tab_0.update()
      btn_tab_1.update()
      btn_tab_2.update()
    except Exception:
      pass

  btn_tab_0.on_click = lambda _: cambiar_tab(0)
  btn_tab_1.on_click = lambda _: cambiar_tab(1)
  btn_tab_2.on_click = lambda _: cambiar_tab(2)

  def _aplicar_datos_ui(bal: dict, detalles: dict, inicial: bool = False):
    datos_cache["conciliados"] = detalles.get("conciliados", [])
    datos_cache["no_acreditados"] = detalles.get("no_acreditados", [])
    datos_cache["abonos_huerfanos"] = detalles.get("abonos_huerfanos", [])

    # Actualizar Cédula de Saldo
    if bal["saldo_banco_real"] is not None:
      lbl_saldo_real_banco.value = f"Bs. {formatear_monto_ve(bal['saldo_banco_real'])}"
      lbl_cuadre_estado.value = "✓ Certificado"
      lbl_cuadre_estado.color = COLOR_INCOME
    else:
      lbl_saldo_real_banco.value = "No disponible en archivo"
      lbl_cuadre_estado.value = "Sin saldo"
      lbl_cuadre_estado.color = COLOR_TEXT_MUTED

    lbl_total_comisiones.value = f"-Bs. {formatear_monto_ve(bal['total_comisiones'])} ({bal['cant_comisiones']} tarifas)"
    lbl_total_creditos.value = f"+Bs. {formatear_monto_ve(bal['total_creditos_banco'])}"

    lbl_kpi_conciliados.value = f"Bs. {formatear_monto_ve(bal['monto_conciliado'])}"
    lbl_kpi_no_acred.value = f"Bs. {formatear_monto_ve(bal['monto_no_acreditado'])}"
    lbl_kpi_huerfanos.value = f"Bs. {formatear_monto_ve(bal['monto_huerfanos'])}"

    btn_tab_0.content.value = f"Conciliados ({len(datos_cache['conciliados'])})"
    btn_tab_1.content.value = (
        f"Sin Acreditar ({len(datos_cache['no_acreditados'])})"
    )
    btn_tab_2.content.value = (
        f"Abonos Banco ({len(datos_cache['abonos_huerfanos'])})"
    )

    renderizar_lista_actual(inicial=inicial)
    if not inicial:
      try:
        card_balance_bancario.update()
        lbl_kpi_conciliados.update()
        lbl_kpi_no_acred.update()
        lbl_kpi_huerfanos.update()
        btn_tab_0.update()
        btn_tab_1.update()
        btn_tab_2.update()
      except Exception:
        pass

  async def recargar_datos_asincronos():
    banco_sel = dropdown_banco.value if dropdown_banco else None
    if banco_sel in ["Autodetectar", "Todos", "Todos los Bancos"]:
      banco_sel = None

    bal = await asyncio.to_thread(obtener_balance_bancario_y_comisiones, banco_sel)
    detalles = await asyncio.to_thread(obtener_detalles_conciliacion_todos, banco_sel)
    _aplicar_datos_ui(bal, detalles, inicial=False)

  def on_banco_filtro_cambiado(e=None):
    page.run_task(recargar_datos_asincronos)

  dropdown_banco.on_select = on_banco_filtro_cambiado

  if file_picker is None:
    file_picker = ft.FilePicker()

  async def seleccionar_extracto(e):
    ruta_temporal_creada = None
    try:
      res = await file_picker.pick_files(
          file_type=ft.FilePickerFileType.CUSTOM,
          allowed_extensions=["csv", "xlsx", "xls", "txt"],
          dialog_title="Seleccionar Extracto Bancario Oficial",
          with_data=True,
      )

      archivos = res if isinstance(res, list) else getattr(res, "files", [])
      if archivos and len(archivos) > 0:
        archivo = archivos[0]
        ruta_archivo = getattr(archivo, "path", None)
        bytes_archivo = getattr(archivo, "bytes", None)
        nombre_archivo = getattr(archivo, "name", None) or "extracto.xlsx"

        if (not ruta_archivo or not os.path.exists(str(ruta_archivo))) and bytes_archivo:
          import tempfile
          tmp_dir = (os.environ.get("FLET_APP_STORAGE_TEMP") or "").strip() or tempfile.gettempdir()
          os.makedirs(tmp_dir, exist_ok=True)
          ext = os.path.splitext(nombre_archivo)[1] or ".xlsx"
          fd, ruta_temporal_creada = tempfile.mkstemp(prefix="adia_ext_", suffix=ext, dir=tmp_dir)
          with os.fdopen(fd, "wb") as f_tmp:
            f_tmp.write(bytes(bytes_archivo))
          ruta_archivo = ruta_temporal_creada

        if ruta_archivo:
          try:
            progreso.visible = True
            lbl_estado.value = (
                "Extrayendo movimientos, comisiones y saldos oficiales..."
            )
            lbl_estado.color = COLOR_ACCENT
            page.update()

            banco_sel = dropdown_banco.value or "Autodetectar"
            exito_p, movs, msg_p = await asyncio.to_thread(
                parsear_extracto_bancario, ruta_archivo, banco_sel
            )

            if not exito_p:
              progreso.visible = False
              lbl_estado.value = f"⚠️ {msg_p}"
              lbl_estado.color = COLOR_EXPENSE
              page.update()
              mostrar_snackbar(
                  page, f"Error al leer extracto: {msg_p}", es_exito=False
              )
              return

            from src.database.database import insertar_movimientos_banco_lote

            insertados = await asyncio.to_thread(
                insertar_movimientos_banco_lote, movs
            )
            res_conc = await asyncio.to_thread(
                ejecutar_conciliacion_completa, banco_sel
            )

            progreso.visible = False
            lbl_estado.value = (
                f"✓ {insertados} operaciones guardadas. Conciliados nuevos:"
                f" {res_conc.get('conciliados_nuevos', 0)} (Exactos:"
                f" {res_conc.get('nivel_1_exacto', 0)}, Sufijo:"
                f" {res_conc.get('nivel_2_sufijo', 0)})"
            )
            lbl_estado.color = COLOR_INCOME
            page.update()

            mostrar_snackbar(
                page,
                f"✅ Auditoría completada: {res_conc.get('conciliados_nuevos', 0)}"
                " comprobantes conciliados.",
                es_exito=True,
            )
            await recargar_datos_asincronos()

          finally:
            # Limpieza estricta: solo borrar archivos temporales propios en FLET_APP_STORAGE_TEMP / tempdir
            try:
              import tempfile
              if ruta_temporal_creada and os.path.exists(ruta_temporal_creada):
                os.remove(ruta_temporal_creada)
              else:
                dirs_temp = [
                    os.path.realpath(d)
                    for d in [
                        (os.environ.get("FLET_APP_STORAGE_TEMP") or "").strip(),
                        tempfile.gettempdir(),
                    ]
                    if d
                ]
                ruta_real = os.path.realpath(str(ruta_archivo))
                if any(ruta_real.startswith(td + os.sep) for td in dirs_temp) and os.path.exists(ruta_real):
                  os.remove(ruta_real)
            except Exception as e_del:
              print(f"⚠️ Aviso al limpiar archivo temporal: {e_del}")

            gc.collect()

    except Exception as ex:
      progreso.visible = False
      lbl_estado.value = f"Error al procesar: {ex}"
      lbl_estado.color = COLOR_EXPENSE
      page.update()
      mostrar_snackbar(page, f"Fallo al procesar: {ex}", es_exito=False)

  async def accion_optimizar_bd(e):
    mostrar_snackbar(page, "Optimizando y compactando base de datos...", es_exito=True)
    from src.database.database import purgar_movimientos_banco_duplicados, compactar_y_limpiar_base_datos
    purgados = await asyncio.to_thread(purgar_movimientos_banco_duplicados)
    await asyncio.to_thread(compactar_y_limpiar_base_datos)
    await recargar_datos_asincronos()
    mostrar_snackbar(page, f"✓ Base de datos optimizada ({purgados} duplicados purgados y espacio liberado).", es_exito=True)

  # Poblado inicial síncrono sin invocar .update() antes de montar el árbol
  try:
    _aplicar_datos_ui(
        obtener_balance_bancario_y_comisiones(None),
        obtener_detalles_conciliacion_todos(None),
        inicial=True,
    )
  except Exception:
    pass

  # Carga inicial asíncrona si hay sesión de página activa
  if page and hasattr(page, "run_task"):
    page.run_task(recargar_datos_asincronos)

  return ft.ListView(
      expand=True,
      spacing=14,
      padding=ft.Padding.symmetric(horizontal=16, vertical=12),
      controls=[
          ft.Row(
              alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
              vertical_alignment=ft.CrossAxisAlignment.CENTER,
              controls=[
                  ft.Text(
                      "Conciliación Bancaria",
                      size=16,
                      weight=ft.FontWeight.BOLD,
                      color=ft.Colors.WHITE,
                  ),
                  ft.Row(
                      spacing=4,
                      vertical_alignment=ft.CrossAxisAlignment.CENTER,
                      controls=[
                          ft.IconButton(
                              icon=ft.Icons.CLEANING_SERVICES_ROUNDED,
                              icon_color=COLOR_TEXT_MUTED,
                              icon_size=18,
                              tooltip="Limpiar duplicados y compactar BD",
                              on_click=accion_optimizar_bd,
                          ),
                          ft.Text(
                              "Auditoría Doble Vía",
                              size=11,
                              color=COLOR_ACCENT,
                              weight=ft.FontWeight.W_600,
                          ),
                      ],
                  ),
              ],
          ),
          # 1. Cédula de Auditoría con Saldo Certificado y Comisiones
          card_balance_bancario,
          # 2. Carga de Extracto
          ft.Container(
              bgcolor=COLOR_SURFACE,
              border_radius=ft.BorderRadius.all(16),
              border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
              padding=ft.Padding.all(16),
              content=ft.Column(
                  spacing=10,
                  controls=[
                      dropdown_banco,
                      progreso,
                      lbl_estado,
                      ft.FilledButton(
                          content=ft.Row(
                              [
                                  ft.Icon(
                                      ft.Icons.FILE_OPEN_ROUNDED,
                                      color=COLOR_ON_ACCENT,
                                      size=16,
                                  ),
                                  ft.Text(
                                      "Cargar Extracto Bancario",
                                      weight=ft.FontWeight.BOLD,
                                      color=COLOR_ON_ACCENT,
                                  ),
                              ],
                              alignment=ft.MainAxisAlignment.CENTER,
                              spacing=6,
                          ),
                          style=ft.ButtonStyle(bgcolor=COLOR_ACCENT),
                          height=42,
                          on_click=seleccionar_extracto,
                      ),
                  ],
              ),
          ),
          # 3. KPIs de comprobantes en ResponsiveRow para evitar desbordes en teléfonos
          ft.ResponsiveRow(
              spacing=6,
              run_spacing=6,
              controls=[
                  crear_kpi_mini(
                      "Conciliados", lbl_kpi_conciliados, COLOR_INCOME
                  ),
                  crear_kpi_mini(
                      "Sin Acreditar", lbl_kpi_no_acred, COLOR_EXPENSE
                  ),
                  crear_kpi_mini(
                      "Abonos Banco", lbl_kpi_huerfanos, COLOR_ACCENT
                  ),
              ],
          ),
          # 4. Pestañas y Listado
          ft.Container(
              bgcolor=COLOR_SURFACE,
              border_radius=ft.BorderRadius.all(12),
              padding=ft.Padding.all(4),
              content=ft.Row(
                  spacing=4, controls=[btn_tab_0, btn_tab_1, btn_tab_2]
              ),
          ),
          columna_lista,
          ft.Container(height=24),
      ],
  )
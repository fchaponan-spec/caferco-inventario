import io
import subprocess
import csv
from types import SimpleNamespace
import math
import re
import hashlib
import hmac
from datetime import datetime
import unicodedata

import fitz
import pandas as pd
import streamlit as st
from supabase import create_client

st.set_page_config(
    page_title="CAFERCO | Kardex e Inventario Interno",
    page_icon="📦",
    layout="wide"
)


@st.cache_resource
def cliente():
    url = st.secrets["supabase"]["url"]
    key = st.secrets["supabase"]["key"]
    if not url or not key:
        raise ValueError("Faltan URL o clave de Supabase en Secrets")
    return create_client(url, key)


def db():
    return cliente().schema("caferco")


def leer_todos(tabla, columnas="*", orden="", ascendente=True):
    salida = []
    inicio = 0
    tamano = 500
    while True:
        q = db().table(tabla).select(columnas)
        if orden:
            q = q.order(orden, desc=not ascendente)
        lote = q.range(inicio, inicio + tamano - 1).execute().data or []
        salida.extend(lote)
        if len(lote) < tamano:
            break
        inicio += tamano
    return salida


def productos():
    return pd.DataFrame(
        leer_todos("app_productos", orden="descripcion"),
        columns=["codigo", "descripcion", "unidad", "categoria"]
    )


def movimientos():
    return pd.DataFrame(
        leer_todos("app_movimientos", orden="id"),
        columns=[
            "id", "fecha", "codigo", "tipo",
            "cantidad", "documento", "nota"
        ]
    )


def documentos():
    return pd.DataFrame(
        leer_todos("app_documentos", orden="fecha"),
        columns=["clave", "fecha", "numero"]
    )


def stock():
    p = productos()
    m = movimientos()

    if p.empty:
        return pd.DataFrame(
            columns=[
                "codigo", "descripcion", "unidad",
                "categoria", "stock"
            ]
        )

    if m.empty:
        p["stock"] = 0.0
    else:
        m["cantidad"] = pd.to_numeric(
            m["cantidad"], errors="coerce"
        ).fillna(0)

        m["variacion"] = m["cantidad"] * m["tipo"].isin(
            ["INGRESO", "AJUSTE+"]
        ).map({True: 1, False: -1})

        totales = m.groupby(
            "codigo", as_index=False
        )["variacion"].sum()

        p = p.merge(totales, on="codigo", how="left")
        p["stock"] = p.pop("variacion").fillna(0).round(3)

    return p


def kardex():
    m = movimientos()

    if m.empty:
        return pd.DataFrame(
            columns=[
                "fecha", "codigo", "descripcion", "tipo",
                "ingreso", "salida", "saldo",
                "documento", "nota"
            ]
        )

    p = productos()[["codigo", "descripcion"]]
    m = m.merge(p, on="codigo", how="left")

    m["cantidad"] = pd.to_numeric(
        m["cantidad"], errors="coerce"
    ).fillna(0)

    m["ingreso"] = m["cantidad"].where(
        m["tipo"].isin(["INGRESO", "AJUSTE+"]), 0
    )
    m["salida"] = m["cantidad"].where(
        m["tipo"].isin(["SALIDA", "AJUSTE-"]), 0
    )

    m = m.sort_values(["fecha", "id"])

    m["saldo"] = (
        m["ingreso"] - m["salida"]
    ).groupby(m["codigo"]).cumsum().round(3)

    return m[
        [
            "fecha", "codigo", "descripcion", "tipo",
            "ingreso", "salida", "saldo",
            "documento", "nota"
        ]
    ]


def registrar_movimiento(
    codigo, tipo, cantidad, documento="", nota=""
):
    cantidad = float(cantidad)

    if cantidad <= 0:
        raise ValueError("La cantidad debe ser mayor que cero")

    if tipo not in ("INGRESO", "AJUSTE+", "AJUSTE-"):
        raise ValueError("Tipo de movimiento no permitido")

    if tipo == "AJUSTE-":
        raise ValueError(
            "Los ajustes negativos requieren una operación "
            "transaccional en la base de datos"
        )

    db().table("app_movimientos").insert({
        "codigo": codigo,
        "tipo": tipo,
        "cantidad": cantidad,
        "documento": documento,
        "nota": nota
    }).execute()


def historial_tipo(tipo):
    m = movimientos()
    if m.empty:
        return pd.DataFrame(columns=["id", "fecha", "codigo", "descripcion", "tipo", "cantidad", "documento", "nota"])
    m = m[m["tipo"] == tipo].copy()
    p = productos()
    if not p.empty:
        m = m.merge(p[["codigo", "descripcion"]], on="codigo", how="left")
    else:
        m["descripcion"] = ""
    m["cantidad"] = pd.to_numeric(m["cantidad"], errors="coerce")
    return m[["id", "fecha", "codigo", "descripcion", "tipo", "cantidad", "documento", "nota"]].sort_values("id", ascending=False)


def panel_historial(tipo, prefijo):
    st.divider()
    st.subheader("Historial de " + ("ingresos" if tipo == "INGRESO" else "salidas"))
    h = historial_tipo(tipo)
    if h.empty:
        st.info("Todavía no hay movimientos de este tipo.")
        return
    codigos = ["TODOS"] + sorted(h["codigo"].dropna().astype(str).unique().tolist())
    nombres = dict(zip(h["codigo"].astype(str), h["descripcion"].fillna(h["codigo"]).astype(str)))
    filtro = st.selectbox("Filtrar por producto", codigos,
        format_func=lambda c: "TODOS LOS PRODUCTOS" if c == "TODOS" else nombres.get(str(c), str(c)),
        key=f"{prefijo}_filtro")
    if filtro != "TODOS":
        h = h[h["codigo"] == filtro]
    st.dataframe(h, use_container_width=True, hide_index=True)
    st.download_button(
        "📥 Descargar solo " + ("ingresos" if tipo == "INGRESO" else "salidas") + " en Excel",
        excel(h),
        f"caferco_{prefijo}_{filtro.lower()}.xlsx",
        key=f"{prefijo}_descargar"
    )
    if h.empty:
        return
    st.markdown("**Editar o eliminar un movimiento**")
    opciones = {
        int(r.id): f"ID {int(r.id)} | {r.descripcion or r.codigo} | {r.cantidad:g} | {r.documento or 'Sin documento'}"
        for r in h.itertuples(index=False)
    }
    elegido = st.selectbox("Selecciona el movimiento", list(opciones),
                           format_func=lambda x: opciones[x], key=f"{prefijo}_mov")
    fila = h[h["id"] == elegido].iloc[0]
    with st.form(f"{prefijo}_modificar"):
        accion = st.radio("Acción", ["EDITAR", "ELIMINAR"], horizontal=True)
        cantidad = st.number_input("Nueva cantidad (para editar)", min_value=0.001,
                                   value=float(fila["cantidad"]), step=1.0,
                                   format="%.3f")
        motivo = st.text_input("Motivo de la corrección (obligatorio)")
        confirmar = st.checkbox("Confirmo que revisé el movimiento y su efecto en el stock")
        enviar = st.form_submit_button("Guardar corrección", type="primary")
    if enviar:
        if not confirmar:
            st.error("Marca la casilla de confirmación.")
        elif len(motivo.strip()) < 3:
            st.error("Escribe un motivo de al menos 3 caracteres.")
        else:
            try:
                db().rpc("app_modificar_movimiento", {
                    "p_id": int(elegido),
                    "p_accion": accion,
                    "p_cantidad": float(cantidad) if accion == "EDITAR" else None,
                    "p_motivo": motivo.strip()
                }).execute()
                st.success("Movimiento actualizado. El stock y el Kardex se recalcularán.")
                st.rerun()
            except Exception as e:
                st.error(f"No se pudo modificar el movimiento: {e}")


def excel(df):
    b = io.BytesIO()
    with pd.ExcelWriter(b, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Datos")
    return b.getvalue()


def texto_pdf(archivo):
    with fitz.open(
        stream=archivo.getvalue(), filetype="pdf"
    ) as pdf:
        return "\n".join(
            pagina.get_text(sort=True) for pagina in pdf
        )


def es_imagen(archivo):
    return not archivo.name.lower().endswith(".pdf")


@st.cache_data(show_spinner=False, max_entries=8)
def leer_imagen(datos):
    # OCR local: no se envían documentos a servicios externos.
    with fitz.open(stream=datos) as doc:
        pix = doc[0].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        escala = 595 / pix.width
        resultado = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "spa+eng", "--psm", "6", "tsv"],
            input=pix.tobytes("png"), capture_output=True, timeout=60, check=True)
    palabras = []
    for r in csv.DictReader(io.StringIO(resultado.stdout.decode("utf-8")), delimiter="\t"):
        if r.get("level") != "5" or not r.get("text", "").strip():
            continue
        x,y,w,h = [int(r[k])*escala for k in ("left","top","width","height")]
        palabras.append((x,y,x+w,y+h,r["text"],0,0,0))
    return palabras


def paginas_documento(archivo):
    if es_imagen(archivo):
        palabras = leer_imagen(archivo.getvalue())
        yield SimpleNamespace(number=0, rect=SimpleNamespace(width=595), get_text=lambda modo: palabras)
    else:
        with fitz.open(stream=archivo.getvalue(), filetype="pdf") as pdf:
            yield from pdf


def normalizar_nombre(valor):
    texto = str(valor).upper().replace("½", " 1/2").replace("¼", " 1/4").replace("¾", " 3/4")
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = texto.replace("×", "X").replace("⁄", "/")
    texto = re.sub(r"\s*X\s*(?=\d)", " X ", texto)
    return " ".join(re.sub(r"[^A-Z0-9/]+", " ", texto).split())


def detectar_candidatos_por_nombre(texto, catalogo, archivo=None):
    encontrados, pendientes, filas = [], [], []
    catalogo = catalogo.copy()
    catalogo["clave_nombre"] = catalogo["descripcion"].map(normalizar_nombre)
    if archivo is None:
        return [], ["Adjunta el PDF original."]
    for pagina in paginas_documento(archivo):
            palabras = pagina.get_text("words")
            grupos = []
            for w in sorted(palabras, key=lambda w: ((w[1]+w[3])/2,w[0])):
                y = (w[1]+w[3])/2
                if not grupos or abs(y-grupos[-1][0]) > 3:
                    grupos.append((y, [w]))
                else:
                    grupos[-1][1].append(w)
            encabezado = None
            for i, (y, ws) in enumerate(grupos):
                h = {normalizar_nombre(w[4]): w for w in ws}
                if "CODIGO" in h and "DESCRIPCION" in h and any(k.startswith("CANTIDAD") for k in h):
                    encabezado = (i,h); break
            if encabezado is None:
                pendientes.append(f"Página {pagina.number+1}: tabla no identificada; revisar manualmente.")
                continue
            i,h = encabezado
            cx = h["CODIGO"][0]-2; dx = h["DESCRIPCION"][0]-2
            qk = next(k for k in h if k.startswith("CANTIDAD")); qx = h[qk][0]-25
            ux = h.get("UM", h.get("U M"))
            unido = qk != "CANTIDAD"
            limite_desc = h["MARCA"][0]-2 if "MARCA" in h else (ux[0]-2 if ux else qx)
            limite_cant = min([w[0]-25 for k,w in h.items() if k in ("P", "P UNIT", "IMPORTE") and w[0]>h[qk][0]] or [pagina.rect.width])
            actual = None
            for y,ws in grupos[i+1:]:
                ws = sorted(ws,key=lambda w:w[0]); linea = " ".join(w[4] for w in ws)
                if re.search(r"\b(?:SON:|OBSERVACI[ÓO]N|TOTAL CANTIDAD|OP\. GRAVADA|RESUMEN:|TOTAL PESO)" ,linea,re.I): break
                cod = " ".join(w[4] for w in ws if cx<=w[0]<dx)
                desc = " ".join(w[4] for w in ws if dx<=w[0]<limite_desc)
                if re.fullmatch(r"[A-Z0-9-]{2,}",cod,re.I):
                    actual = {"codigo_pdf":cod,"descripcion_pdf":desc,"cantidad":None,"unidad_pdf":""}
                    filas.append(actual)
                    if unido:
                        campo = " ".join(w[4] for w in ws if qx<=w[0]<limite_cant)
                        m = re.fullmatch(r"([\d,]+(?:\.\d+)?)\s*([A-Z0-9.]+)",campo,re.I)
                        if m: actual.update(cantidad=float(m[1].replace(",","")),unidad_pdf=m[2].upper())
                    elif ux:
                        unidad = " ".join(w[4] for w in ws if ux[0]-2<=w[0]<h[qk][0] and not re.fullmatch(r"[\d,]+(?:\.\d+)?",w[4]))
                        # Cantidad alineada a la derecha; excluir palabras de unidad y precio.
                        nums = [w[4] for w in ws if w[0]>=ux[0]-2 and w[2]<=h[qk][2]+20 and re.fullmatch(r"[\d,]+(?:\.\d+)?",w[4])]
                        actual["unidad_pdf"] = unidad.upper()
                        if len(nums)==1: actual["cantidad"]=float(nums[0].replace(",",""))
                elif actual and desc and not cod:
                    actual["descripcion_pdf"] += " " + desc
    for fila in filas:
        if fila["cantidad"] is None:
            pendientes.append(f"{fila['descripcion_pdf']}: cantidad no identificada; completar manualmente.")
    equivalencias = {"ROLLOS": "ROLLO", "LATAS": "LATA", "UNIDAD": "UND",
                     "UNIDADES": "UND", "UNID": "UND", "KGS": "KG",
                     "CAJAS": "CAJA", "BOLSAS": "BOLSA", "PQT": "PAQ", "PAQUETE": "PAQ", "PAQUETES": "PAQ"}
    for fila in filas:
        descripcion = " ".join(fila["descripcion_pdf"].split())
        clave = normalizar_nombre(descripcion)
        unidad_pdf = equivalencias.get(fila["unidad_pdf"], fila["unidad_pdf"])
        coincidencias = catalogo[catalogo["clave_nombre"] == clave]
        nombre = None
        if len(coincidencias) == 1:
            producto = coincidencias.iloc[0]
            unidad_catalogo = str(producto["unidad"]).upper()
            unidad_catalogo = equivalencias.get(unidad_catalogo, unidad_catalogo)
            # LATA es una presentación de producto. Si el nombre contiene LATA,
            # una LATA del PDF puede corresponder a una UND del catálogo.
            unidad_valida = (unidad_pdf == unidad_catalogo or
                             (unidad_pdf == "PAQ" and unidad_catalogo == "UND" and re.search(r"\(\s*\d+\s*UND\s*\)", descripcion, re.I)) or
                             (unidad_pdf == "LATA" and unidad_catalogo == "UND"
                              and "LATA" in clave.split()))
            if unidad_valida:
                nombre = str(producto["descripcion"])
            else:
                pendientes.append(
                    f"{descripcion}: unidad PDF {unidad_pdf} y catálogo {unidad_catalogo}; revisa la equivalencia.")
        elif len(coincidencias) > 1:
            pendientes.append(f"{descripcion}: hay nombres duplicados en el catálogo.")
        else:
            pendientes.append(f"{descripcion}: no se encontró ese nombre en el catálogo.")
        encontrados.append({"nombre": nombre, "cantidad": fila["cantidad"],
                            "descripcion_pdf": descripcion, "codigo_pdf": fila["codigo_pdf"]})
    if not encontrados:
        pendientes.append("No se identificaron filas con cantidades; revisa el PDF.")
    return encontrados, pendientes




def mostrar_panel():
    st.markdown("## 📊 Dashboard de inventario CAFERCO")
    st.caption("Indicadores calculados con los registros actuales de Supabase. Los movimientos se comparan por unidad de medida.")

    p = productos().copy()
    m = movimientos().copy()
    s = stock().copy()

    if p.empty:
        st.info("Registra productos para visualizar el dashboard.")
        return

    if not m.empty:
        m["cantidad"] = pd.to_numeric(m["cantidad"], errors="coerce").fillna(0)
        m["fecha_dt"] = pd.to_datetime(m["fecha"], errors="coerce", utc=True)
        m = m.merge(
            p[["codigo", "descripcion", "categoria", "unidad"]],
            on="codigo", how="left"
        )
        m["descripcion"] = m["descripcion"].fillna(m["codigo"])
        m["categoria"] = m["categoria"].fillna("SIN CATEGORÍA")
        m["unidad"] = m["unidad"].fillna("SIN UNIDAD")

    hoy = pd.Timestamp.now(tz="UTC")
    st.markdown("#### Filtros del dashboard")
    f1, f2, f3 = st.columns(3)
    with f1:
        periodo = st.selectbox(
            "Periodo",
            ["Últimos 30 días", "Este mes", "Últimos 90 días", "Todo el historial"],
            key="dash_periodo"
        )
    with f2:
        categorias = sorted(p["categoria"].fillna("SIN CATEGORÍA").astype(str).unique())
        categoria = st.selectbox("Categoría", ["TODAS"] + categorias, key="dash_categoria")
    with f3:
        unidades = sorted(p["unidad"].fillna("SIN UNIDAD").astype(str).unique())
        unidad = st.selectbox("Unidad de medida", unidades, key="dash_unidad")

    p_filtrados = p[p["unidad"].fillna("SIN UNIDAD") == unidad].copy()
    if categoria != "TODAS":
        p_filtrados = p_filtrados[
            p_filtrados["categoria"].fillna("SIN CATEGORÍA") == categoria
        ]
    codigos = set(p_filtrados["codigo"])
    s_filtrado = s[s["codigo"].isin(codigos)].copy()

    if m.empty:
        vista = m.copy()
    else:
        vista = m[m["codigo"].isin(codigos)].copy()
        if periodo == "Últimos 30 días":
            vista = vista[vista["fecha_dt"] >= hoy - pd.Timedelta(days=30)]
        elif periodo == "Últimos 90 días":
            vista = vista[vista["fecha_dt"] >= hoy - pd.Timedelta(days=90)]
        elif periodo == "Este mes":
            vista = vista[
                (vista["fecha_dt"].dt.year == hoy.year) &
                (vista["fecha_dt"].dt.month == hoy.month)
            ]

    entradas = ["INGRESO", "AJUSTE+"]
    salidas = ["SALIDA", "AJUSTE-"]
    cantidad_ingresos = float(vista.loc[vista["tipo"].isin(entradas), "cantidad"].sum()) if not vista.empty else 0
    cantidad_salidas = float(vista.loc[vista["tipo"].isin(salidas), "cantidad"].sum()) if not vista.empty else 0
    cantidad_stock = float(pd.to_numeric(s_filtrado["stock"], errors="coerce").fillna(0).sum()) if not s_filtrado.empty else 0
    productos_movidos = int(vista["codigo"].nunique()) if not vista.empty else 0

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Stock actual", f"{cantidad_stock:,.2f} {unidad}")
    k2.metric("Ingresos del periodo", f"{cantidad_ingresos:,.2f} {unidad}")
    k3.metric("Salidas del periodo", f"{cantidad_salidas:,.2f} {unidad}")
    k4.metric("Productos con movimiento", f"{productos_movidos:,}")
    st.caption(
        "El stock es el saldo actual, mientras que ingresos y salidas corresponden al periodo elegido. "
        "Los ajustes se incluyen en sus respectivas direcciones."
    )

    t1, t2, t3 = st.tabs([
        "🏆 Productos más movidos",
        "📈 Tendencia de movimientos",
        "📦 Stock y alertas"
    ])

    with t1:
        st.subheader("Ranking de productos con mayor movimiento")
        st.caption("Movimiento total = entradas + salidas, agrupadas por producto y en la misma unidad.")
        if vista.empty:
            st.info("No existen movimientos para estos filtros.")
        else:
            datos = vista[vista["tipo"].isin(entradas + salidas)].copy()
            datos["Entradas"] = datos["cantidad"].where(datos["tipo"].isin(entradas), 0)
            datos["Salidas"] = datos["cantidad"].where(datos["tipo"].isin(salidas), 0)
            ranking = datos.groupby(["codigo", "descripcion"], as_index=False)[["Entradas", "Salidas"]].sum()
            ranking["Movimiento total"] = ranking["Entradas"] + ranking["Salidas"]
            ranking = ranking.sort_values("Movimiento total", ascending=False)
            top = ranking.head(10).copy()
            top["Producto"] = top["descripcion"] + " (" + top["codigo"].astype(str) + ")"
            st.bar_chart(
                top.set_index("Producto")[["Entradas", "Salidas"]],
                horizontal=True,
                use_container_width=True
            )
            st.dataframe(
                ranking.rename(columns={"descripcion": "Producto", "codigo": "Código"}),
                use_container_width=True,
                hide_index=True
            )
            st.download_button(
                "⬇️ Descargar ranking Excel",
                excel(ranking),
                file_name="caferco_ranking_productos.xlsx",
                key="dash_ranking_excel"
            )

    with t2:
        st.subheader("Evolución de ingresos y salidas")
        if vista.empty or vista["fecha_dt"].isna().all():
            st.info("No hay movimientos con fechas válidas para mostrar.")
        else:
            datos = vista[vista["tipo"].isin(entradas + salidas)].copy()
            datos = datos.dropna(subset=["fecha_dt"])
            if datos.empty:
                st.info("No hay movimientos para estos filtros.")
            else:
                datos["Día"] = datos["fecha_dt"].dt.date
                datos["Ingresos"] = datos["cantidad"].where(datos["tipo"].isin(entradas), 0)
                datos["Salidas"] = datos["cantidad"].where(datos["tipo"].isin(salidas), 0)
                diario = datos.groupby("Día", as_index=False)[["Ingresos", "Salidas"]].sum()
                st.line_chart(diario.set_index("Día"), use_container_width=True)
                st.download_button(
                    "⬇️ Descargar tendencia Excel",
                    excel(diario),
                    file_name="caferco_tendencia_movimientos.xlsx",
                    key="dash_tendencia_excel"
                )

    with t3:
        st.subheader("Estado del stock por producto")
        if s_filtrado.empty:
            st.info("No hay productos en esta selección.")
        else:
            s_filtrado["stock"] = pd.to_numeric(
                s_filtrado["stock"], errors="coerce"
            ).fillna(0)
            sin_stock = int((s_filtrado["stock"] <= 0).sum())
            st.metric("Productos sin stock o con saldo negativo", sin_stock)
            st.dataframe(
                s_filtrado.sort_values("stock"),
                use_container_width=True,
                hide_index=True
            )
            st.caption(
                "Las alertas de stock mínimo configurables se pueden añadir después; "
                "por ahora se señalan productos con saldo cero o negativo."
            )
            st.download_button(
                "⬇️ Descargar stock filtrado Excel",
                excel(s_filtrado),
                file_name="caferco_stock_dashboard.xlsx",
                key="dash_stock_excel"
            )

def exigir_acceso():
    try:
        usuario_valido = str(
            st.secrets["auth"]["username"]
        )
        clave_valida = str(
            st.secrets["auth"]["password"]
        )
    except (KeyError, FileNotFoundError):
        st.error(
            "Configura [auth] con username y password "
            "en Streamlit Secrets."
        )
        st.stop()

    if not st.session_state.get("autenticado", False):
        st.title("🔐 CAFERCO | Acceso privado")

        with st.form("login"):
            usuario = st.text_input("Usuario")
            clave = st.text_input(
                "Contraseña", type="password"
            )
            enviar = st.form_submit_button("Ingresar")

        if enviar:
            if (
                hmac.compare_digest(usuario, usuario_valido)
                and hmac.compare_digest(clave, clave_valida)
            ):
                st.session_state["autenticado"] = True
                st.rerun()
            else:
                st.error("Usuario o contraseña incorrectos")

        st.stop()

    with st.sidebar:
        st.caption("Sesión iniciada")
        if st.button("Cerrar sesión"):
            st.session_state["autenticado"] = False
            st.rerun()


exigir_acceso()

st.title("📦 CAFERCO | Kardex e Inventario Interno")
st.caption(
    "Datos en Supabase · Revisar cada salida PDF "
    "antes de descontar stock"
)

try:
    db().table("app_productos").select(
        "codigo"
    ).limit(1).execute()
except Exception as e:
    st.error(
        "No se pudo conectar al esquema caferco de Supabase. "
        "Revisa URL, clave, esquema expuesto y permisos."
    )
    st.code(str(e))
    st.stop()


tabs = st.tabs([
    "📈 Panel",
    "📦 Productos",
    "➕ Ingresos",
    "📄 Salidas",
    "📊 Stock / Kardex",
    "🧮 Inventario físico",
    "⬇️ Respaldo"
])


with tabs[0]:
    mostrar_panel()


with tabs[1]:
    st.subheader("Catálogo de productos")
    st.caption("Registra, edita o elimina productos. El código no se modifica para proteger el Kardex.")

    with st.expander("➕ Agregar producto nuevo", expanded=False):
        with st.form("nuevo_producto", clear_on_submit=True):
            c1, c2 = st.columns(2)
            codigo = c1.text_input("Código único").strip().upper()
            descripcion = c2.text_input("Descripción / medida").strip()
            unidad = c1.selectbox("Unidad", ["UND", "ROLLO", "KG", "CAJA", "M", "M2"])
            categoria = c2.text_input("Categoría (mallas, clavos, alambres, etc.)").strip()
            guardar = st.form_submit_button("Guardar producto")
        if guardar:
            if not codigo or not descripcion:
                st.error("Ingresa código y descripción")
            else:
                try:
                    db().table("app_productos").insert({
                        "codigo": codigo,
                        "descripcion": descripcion,
                        "unidad": unidad,
                        "categoria": categoria
                    }).execute()
                    st.success("Producto guardado")
                    st.rerun()
                except Exception as e:
                    st.error(f"No se pudo guardar el producto: {e}")

    p_catalogo = productos()
    st.dataframe(p_catalogo, use_container_width=True, hide_index=True)

    if not p_catalogo.empty:
        etiquetas_producto = {
            str(r.codigo): f"{r.descripcion} — {r.codigo}"
            for r in p_catalogo.itertuples()
        }
        st.divider()
        st.subheader("Administrar productos existentes")
        producto_seleccionado = st.selectbox(
            "Selecciona el producto que deseas modificar o eliminar",
            list(etiquetas_producto),
            format_func=lambda c: etiquetas_producto[c],
            key="admin_producto_codigo"
        )
        actual = p_catalogo[p_catalogo["codigo"] == producto_seleccionado].iloc[0]
        pesta_editar, pesta_eliminar = st.tabs(["✏️ Editar producto", "🗑️ Eliminar producto"])

        with pesta_editar:
            with st.form("editar_producto_form"):
                codigo_nuevo = st.text_input(
                    "Código del producto (editable)", value=str(actual["codigo"]),
                    help="Si cambias el código, los movimientos y conteos asociados deben conservarse. Ejecuta primero el SQL adjunto."
                ).strip()
                descripcion_nueva = st.text_input(
                    "Descripción / medida", value=str(actual["descripcion"])
                ).strip()
                unidades_disponibles = ["UND", "ROLLO", "KG", "CAJA", "M", "M2"]
                unidad_actual = str(actual["unidad"])
                if unidad_actual not in unidades_disponibles:
                    unidades_disponibles.append(unidad_actual)
                unidad_nueva = st.selectbox(
                    "Unidad", unidades_disponibles,
                    index=unidades_disponibles.index(unidad_actual)
                )
                categoria_nueva = st.text_input(
                    "Categoría", value=str(actual["categoria"])
                ).strip()
                confirmar_edicion = st.form_submit_button("💾 Guardar cambios")
            if confirmar_edicion:
                if not codigo_nuevo or not descripcion_nueva or not categoria_nueva:
                    st.error("El código, la descripción y la categoría no pueden estar vacíos.")
                else:
                    try:
                        # No permitir cambiar unidad cuando existen movimientos:
                        # alteraría el significado de cantidades históricas.
                        if unidad_nueva != unidad_actual:
                            referencias = db().table("app_movimientos").select("id").eq(
                                "codigo", producto_seleccionado
                            ).limit(1).execute().data or []
                            if referencias:
                                raise ValueError(
                                    "No puedes cambiar la unidad de un producto con movimientos. "
                                    "Conserva la unidad original para no alterar el Kardex."
                                )
                        if codigo_nuevo != producto_seleccionado:
                            duplicados = db().table("app_productos").select("codigo").eq(
                                "codigo", codigo_nuevo
                            ).limit(1).execute().data or []
                            if duplicados:
                                raise ValueError("El nuevo código ya existe. Usa uno diferente.")
                        # Con las claves foráneas ON UPDATE CASCADE del SQL adjunto,
                        # la base actualiza los códigos relacionados en una operación atómica.
                        db().table("app_productos").update({
                            "codigo": codigo_nuevo,
                            "descripcion": descripcion_nueva,
                            "unidad": unidad_nueva,
                            "categoria": categoria_nueva
                        }).eq("codigo", producto_seleccionado).execute()
                        st.success("Producto actualizado correctamente")
                        st.rerun()
                    except Exception as e:
                        st.error(f"No se pudo editar: {e}")

        with pesta_eliminar:
            st.warning(
                "Solo se pueden eliminar productos sin movimientos ni conteos físicos. "
                "Los productos con historial deben conservarse para no afectar el Kardex."
            )
            st.write("**Producto:**", str(actual["descripcion"]))
            st.write("**Código:**", producto_seleccionado)
            with st.form("eliminar_producto_form"):
                confirmar_borrado = st.checkbox(
                    "Confirmo que deseo eliminar este producto del catálogo"
                )
                eliminar = st.form_submit_button("🗑️ Eliminar definitivamente")
            if eliminar:
                if not confirmar_borrado:
                    st.error("Marca la casilla de confirmación.")
                else:
                    try:
                        tiene_movimientos = db().table("app_movimientos").select("id").eq(
                            "codigo", producto_seleccionado
                        ).limit(1).execute().data or []
                        if tiene_movimientos:
                            st.error(
                                "No se puede eliminar: este producto tiene movimientos "
                                "de inventario. Se conserva para proteger el Kardex."
                            )
                        else:
                            # La FK de conteos físicos y otras relaciones de Supabase
                            # deben impedir el borrado si existen registros asociados.
                            tiene_conteos = db().table("app_conteos_fisicos").select("id").eq(
                                "codigo", producto_seleccionado
                            ).limit(1).execute().data or []
                            if tiene_conteos:
                                st.error(
                                    "No se puede eliminar: este producto tiene conteos físicos."
                                )
                            else:
                                db().table("app_productos").delete().eq(
                                    "codigo", producto_seleccionado
                                ).execute()
                                st.success("Producto eliminado del catálogo")
                                st.rerun()
                    except Exception as e:
                        st.error(f"No se pudo eliminar: {e}")

with tabs[2]:
    st.subheader("Registrar ingreso de mercadería")
    st.info("Selecciona el producto y escribe la cantidad. No se registrará nada sin tu confirmación.")

    p = productos()
    if p.empty:
        st.info("Primero registra un producto.")
    else:
        etiquetas = {
            str(r.codigo): f"{r.descripcion} — {r.codigo}"
            for r in p.itertuples()
        }
        with st.form("ingreso_seguro", clear_on_submit=True):
            codigo_ingreso = st.selectbox(
                "Producto",
                options=list(etiquetas.keys()),
                index=None,
                placeholder="Seleccione un producto",
                format_func=lambda c: etiquetas[c]
            )
            cantidad_texto = st.text_input(
                "Cantidad ingresada",
                value="",
                placeholder="Escribe la cantidad real (ejemplo: 12)"
            )
            documento_ingreso = st.text_input("Guía / documento de ingreso")
            nota_ingreso = st.text_input("Observación")
            confirmar_ingreso = st.checkbox(
                "Confirmo que revisé el producto y la cantidad ingresada"
            )
            enviar_ingreso = st.form_submit_button(
                "Registrar ingreso", type="primary"
            )

        if enviar_ingreso:
            try:
                if codigo_ingreso is None:
                    raise ValueError("Debes seleccionar un producto.")
                if not cantidad_texto.strip():
                    raise ValueError("Debes escribir la cantidad ingresada.")
                try:
                    cantidad_ingreso = float(cantidad_texto.strip().replace(",", "."))
                except ValueError:
                    raise ValueError("Escribe una cantidad numérica válida.")
                import math
                if not math.isfinite(cantidad_ingreso) or cantidad_ingreso <= 0:
                    raise ValueError("La cantidad debe ser un número mayor que cero.")
                if not confirmar_ingreso:
                    raise ValueError("Debes marcar la confirmación antes de guardar.")

                registrar_movimiento(
                    codigo_ingreso,
                    "INGRESO",
                    cantidad_ingreso,
                    documento_ingreso.strip(),
                    nota_ingreso.strip()
                )
                st.success(
                    f"Ingreso registrado: {etiquetas[codigo_ingreso]} "
                    f"— {cantidad_ingreso:g}"
                )
                st.rerun()
            except ValueError as e:
                st.error(str(e))
            except Exception as e:
                st.error(f"No se pudo registrar: {e}")

    panel_historial("INGRESO", "ingresos")


with tabs[3]:
    st.subheader(
        "Salida por documento o imagen — revisión obligatoria"
    )

    st.warning(
        "La extracción del PDF puede equivocarse. "
        "Comprueba manualmente nombres y cantidades "
        "antes de confirmar."
    )

    p = productos()

    if p.empty:
        st.info(
            "Registra productos antes de procesar salidas"
        )
    else:
        ciclo = st.session_state.get("salida_ciclo", 0)
        aviso = st.session_state.pop("salida_aviso", None)
        if aviso:
            st.success(aviso)
        archivo = st.file_uploader(
            "Adjunta PDF, captura o fotografía",
            type=["pdf", "png", "jpg", "jpeg", "webp"],
            key=f"salida_archivo_{ciclo}"
        )

        numero = st.text_input(
            "Número de guía / documento",
            value=(re.sub(r"^\d{11}-\d{2}-", "", archivo.name.rsplit(".", 1)[0]) if archivo and not es_imagen(archivo) else ""),
            key=f"numero_guia_{ciclo}_" + (hashlib.sha256(archivo.getvalue()).hexdigest() if archivo else "vacio")
        ).strip()

        if archivo:
            huella = hashlib.sha256(
                archivo.getvalue()
            ).hexdigest()

            st.caption(f"Archivo: {archivo.name}")

            try:
                if es_imagen(archivo):
                    st.image(archivo.getvalue(), caption="Captura adjunta", width=500)
                    try:
                        texto = " ".join(w[4] for w in leer_imagen(archivo.getvalue()))
                    except Exception as error_ocr:
                        texto = ""
                        st.warning(f"OCR no disponible. Puedes completar las filas manualmente: {error_ocr}")
                else:
                    texto = texto_pdf(archivo)

                with st.expander(
                    "Ver texto extraído del PDF"
                ):
                    st.text(
                        texto[:15000]
                        or "PDF sin texto seleccionable"
                    )

                if st.session_state.get("pdf_parser_version") != 6 or st.session_state.get("pdf_hash") != huella or st.session_state.get("pdf_catalogo") != hashlib.sha256(p.to_json().encode()).hexdigest():
                    st.session_state["pdf_parser_version"] = 6
                    st.session_state["pdf_hash"] = huella
                    st.session_state["pdf_catalogo"] = hashlib.sha256(p.to_json().encode()).hexdigest()
                    try:
                        candidatos, no_reconocidas = detectar_candidatos_por_nombre(texto, p, archivo)
                    except Exception as error_lectura:
                        candidatos, no_reconocidas = [], [f"Lectura no disponible: {error_lectura}"]
                    st.session_state["lineas_pdf"] = pd.DataFrame(candidatos, columns=["nombre", "cantidad", "descripcion_pdf", "codigo_pdf"])
                    st.session_state["lineas_pdf"].insert(0, "descontar", False)
                    st.session_state["lineas_no_reconocidas"] = no_reconocidas

            except Exception as e:
                st.error(
                    f"No se pudo leer el PDF: {e}"
                )
                st.stop()

            st.caption("La lectura identifica NOMBRES y CANTIDADES en las columnas de la guía. Los códigos impresos solo ayudan a verificar. Revisa todo antes de descontar.")
            pendientes = st.session_state.get("lineas_no_reconocidas", [])
            if pendientes:
                with st.expander(f"Líneas no reconocidas automáticamente ({len(pendientes)})"):
                    st.text("\n".join(pendientes[:150]))
            st.caption("Marca Descontar únicamente en los productos que deseas registrar. Si un producto marcado no tiene nombre, selecciónalo del catálogo. Los demás se omitirán.")

            editadas = st.data_editor(
                st.session_state["lineas_pdf"],
                num_rows="dynamic",
                use_container_width=True,
                hide_index=True,
                column_config={
                    "descontar": st.column_config.CheckboxColumn("Descontar", default=False),
                    "nombre": st.column_config.SelectboxColumn(
                        "Nombre completo del producto",
                        options=p["descripcion"].dropna().unique().tolist(),
                        required=False
                    ),
                    "cantidad": st.column_config.NumberColumn(
                        "Cantidad", min_value=0.001, format="%.3f", required=True
                    ),
                    "descripcion_pdf": st.column_config.TextColumn("Descripción leída del PDF", disabled=True),
                    "codigo_pdf": st.column_config.TextColumn("Código impreso (referencia)", disabled=True)
                },
                key=f"editor_pdf_{ciclo}_{huella}_{st.session_state.get('pdf_catalogo', '')[:10]}"
            )

            seleccionadas = editadas.loc[editadas["descontar"].fillna(False).astype(bool)].copy()
            st.info(f"Productos seleccionados: {len(seleccionadas)} | Líneas omitidas: {len(editadas) - len(seleccionadas)}")
            st.warning("Las líneas omitidas no se descontarán. La misma guía podría quedar registrada como procesada y no admitir una segunda carga.")

            st.subheader("Stock disponible")

            st.dataframe(
                stock(),
                use_container_width=True,
                hide_index=True
            )

            confirmar = st.checkbox(
                "He revisado el PDF, los nombres, "
                "las cantidades y el número de guía", key=f"confirmar_salida_{ciclo}_{huella}"
            )

            if st.button(
                "Confirmar salida y descontar stock",
                type="primary",
                disabled=not confirmar
            ):
                try:
                    if not numero:
                        raise ValueError(
                            "Escribe el número de guía"
                        )

                    if seleccionadas.empty:
                        raise ValueError(
                            "Marca Descontar en al menos un producto"
                        )

                    if seleccionadas[
                        ["nombre", "cantidad"]
                    ].isna().any().any():
                        raise ValueError(
                            "Hay productos marcados sin identificar. Selecciona su nombre o desmarca Descontar."
                        )

                    lineas = []
                    # Solo nombres únicos: no se adivina un código si hay descripciones duplicadas.
                    conteos_nombres = p["descripcion"].value_counts()
                    mapa_nombres = dict(zip(p["descripcion"], p["codigo"]))
                    for fila in seleccionadas.itertuples(index=False):
                        nombre = str(fila.nombre)
                        if nombre not in mapa_nombres or conteos_nombres[nombre] != 1:
                            raise ValueError(f"Nombre no encontrado o duplicado: {nombre}. Corrige el catálogo antes de continuar.")
                        if not math.isfinite(float(fila.cantidad)) or float(fila.cantidad) <= 0:
                            raise ValueError("La cantidad debe ser mayor que cero")
                        lineas.append({"codigo": str(mapa_nombres[nombre]), "cantidad": float(fila.cantidad)})

                    numero = numero.strip().upper()
                    previos = documentos()
                    def clave_numero(n):
                        partes = str(n).strip().upper().rsplit("-", 1)
                        return partes[0] + "-" + str(int(partes[1])) if len(partes)==2 and partes[1].isdigit() else str(n).strip().upper()
                    if not previos.empty and previos["numero"].map(clave_numero).eq(clave_numero(numero)).any():
                        raise ValueError("Este número de documento ya fue registrado. Revisa el historial antes de continuar.")
                    db().rpc(
                        "app_registrar_salida",
                        {
                            "p_clave": huella,
                            "p_numero": numero,
                            "p_archivo": archivo.name,
                            "p_lineas": lineas
                        }
                    ).execute()

                    st.session_state["salida_aviso"] = f"Salida {numero} registrada. Stock actualizado. Puedes cargar otro documento."
                    for k in ("pdf_hash", "pdf_catalogo", "lineas_pdf", "lineas_no_reconocidas"):
                        st.session_state.pop(k, None)
                    st.session_state["salida_ciclo"] = ciclo + 1
                    st.rerun()

                except Exception as e:
                    st.error(
                        f"No se registró la salida: {e}"
                    )

    panel_historial("SALIDA", "salidas")


with tabs[4]:
    st.subheader("Stock actualizado")

    s = stock()

    st.dataframe(
        s,
        use_container_width=True,
        hide_index=True
    )

    st.download_button(
        "Descargar stock Excel",
        excel(s),
        "stock_caferco.xlsx"
    )

    st.subheader("Kardex histórico")

    k = kardex()

    if not k.empty:
        opciones = ["TODOS"] + sorted(
            k["codigo"].dropna().unique().tolist()
        )

        nombres_k = dict(zip(k["codigo"].astype(str), k["descripcion"].fillna(k["codigo"]).astype(str)))
        elegido = st.selectbox(
            "Filtrar por producto", opciones,
            format_func=lambda c: "TODOS LOS PRODUCTOS" if c == "TODOS" else nombres_k.get(str(c), str(c))
        )

        if elegido != "TODOS":
            k = k[k["codigo"] == elegido]

    st.dataframe(
        k,
        use_container_width=True,
        hide_index=True
    )

    st.download_button(
        "Descargar Kardex Excel",
        excel(k),
        "kardex_caferco.xlsx"
    )


with tabs[5]:
    st.subheader("Inventario físico — conteos guardados")
    st.caption("Los conteos se guardan en Supabase. No modifican el stock del Kardex.")
    s = stock()
    if s.empty:
        st.info("Todavía no hay productos")
    else:
        try:
            registros = pd.DataFrame(
                leer_todos("app_conteos_fisicos", orden="id", ascendente=False),
                columns=["id", "codigo", "cantidad", "stock_al_contar", "registrado_en", "observacion"]
            )
        except Exception as e:
            st.error("Primero ejecuta el SQL de conteo físico en Supabase.")
            st.code(str(e))
            st.stop()

        # El último conteo registrado de cada producto es el que se muestra.
        ultimos = (
            registros.drop_duplicates(subset=["codigo"], keep="first")
            if not registros.empty else pd.DataFrame(columns=["codigo", "cantidad", "registrado_en"])
        )
        fisico = s.merge(
            ultimos[["codigo", "cantidad", "registrado_en"]].rename(
                columns={"cantidad": "conteo_fisico", "registrado_en": "fecha_conteo"}
            ), on="codigo", how="left"
        )
        fisico["conteo_fisico"] = pd.to_numeric(fisico["conteo_fisico"], errors="coerce")
        fisico["diferencia"] = fisico["conteo_fisico"] - pd.to_numeric(fisico["stock"], errors="coerce")

        st.subheader("Registrar o corregir conteo")
        nombres = {str(r.codigo): str(r.descripcion) for r in s.itertuples()}
        with st.form("guardar_conteo_fisico", clear_on_submit=False):
            codigo_conteo = st.selectbox(
                "Producto a contar", list(nombres.keys()),
                format_func=lambda c: nombres.get(str(c), str(c))
            )
            anterior = ultimos[ultimos["codigo"] == codigo_conteo]
            if not anterior.empty:
                st.caption(f"Último conteo guardado: {float(anterior.iloc[0]['cantidad']):.3f}")
            else:
                st.caption("Este producto todavía no tiene conteo guardado")
            cantidad_conteo = st.number_input(
                "Cantidad física contada", min_value=0.0, value=0.0,
                step=1.0, format="%.3f"
            )
            observacion_conteo = st.text_input("Observación (opcional)")
            aceptar = st.checkbox("Confirmo que verifiqué esta cantidad en almacén")
            guardar_conteo = st.form_submit_button("Guardar conteo físico")

        if guardar_conteo:
            if not aceptar:
                st.warning("Marca la confirmación antes de guardar.")
            else:
                try:
                    stock_actual = stock()
                    valor_stock = float(stock_actual.loc[
                        stock_actual["codigo"] == codigo_conteo, "stock"
                    ].iloc[0])
                    db().table("app_conteos_fisicos").insert({
                        "codigo": codigo_conteo,
                        "cantidad": float(cantidad_conteo),
                        "stock_al_contar": valor_stock,
                        "observacion": observacion_conteo.strip()
                    }).execute()
                    st.success("Conteo guardado en Supabase. Se conservará al actualizar la página.")
                    st.rerun()
                except Exception as e:
                    st.error(f"No se pudo guardar el conteo: {e}")

        st.subheader("Último conteo por producto")
        st.caption("Sin conteo: casilla vacía. Una cantidad física de cero solo aparece si fue guardada.")
        st.dataframe(
            fisico[["codigo", "descripcion", "unidad", "stock", "conteo_fisico", "diferencia", "fecha_conteo"]],
            use_container_width=True, hide_index=True
        )
        st.download_button(
            "Descargar último inventario físico Excel", excel(fisico),
            "inventario_fisico_caferco.xlsx", key="descargar_ultimo_conteo"
        )
        st.subheader("Historial de conteos")
        if registros.empty:
            st.info("Aún no hay conteos guardados.")
        else:
            historico = registros.copy()
            historico["descripcion"] = historico["codigo"].map(nombres)
            historico["diferencia_al_contar"] = (
                pd.to_numeric(historico["cantidad"]) -
                pd.to_numeric(historico["stock_al_contar"])
            )
            st.dataframe(historico, use_container_width=True, hide_index=True)
            st.download_button(
                "Descargar historial de conteos Excel", excel(historico),
                "historial_conteos_caferco.xlsx", key="descargar_historial_conteo"
            )


with tabs[6]:
    st.subheader("Copias de seguridad")

    st.info(
        "Descarga periódicamente estos Excel. "
        "No sustituyen un respaldo completo de Supabase."
    )

    st.download_button(
        "Descargar productos Excel",
        excel(productos()),
        "productos_caferco.xlsx"
    )

    st.download_button(
        "Descargar movimientos Excel",
        excel(movimientos()),
        "movimientos_caferco.xlsx"
    )

    st.download_button(
        "Descargar documentos Excel",
        excel(documentos()),
        "documentos_caferco.xlsx"
    )

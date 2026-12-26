import calendar
import json
import urllib.parse
from datetime import datetime, date
from functools import wraps
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, current_app, Response
from extensions import db
from models import Client, Product, DeliveryLog, DeliveryItem

main_bp = Blueprint("main", __name__)


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("main.login"))
        return f(*args, **kwargs)
    return decorated


def format_wa_phone(raw_phone):
    digits = "".join(c for c in str(raw_phone or "") if c.isdigit())
    if len(digits) < 8:
        return ""
    if not digits.startswith("39") and len(digits) <= 10:
        return "39" + digits
    return digits


def ledger_redirect(extra=None):
    params = {"tab": "ledger"}
    client_id = (request.values.get("filter_client_id") or "").strip()
    payment = (request.values.get("filter_payment") or "").strip()
    if client_id:
        params["client_id"] = client_id
    if payment:
        params["payment"] = payment
    if extra:
        params.update(extra)
    return redirect(url_for("main.dashboard", **params))


@main_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "").strip()
        if phone == current_app.config["ADMIN_PHONE"] and password == current_app.config["ADMIN_PASSWORD"]:
            session.permanent = True
            session["logged_in"] = True
            session["admin_name"] = current_app.config["ADMIN_NAME"]
            return redirect(url_for("main.dashboard"))
        flash("Credenziali non valide.", "danger")
    return render_template("login.html")

@main_bp.route("/ping", methods=["GET"])
def ping():
    from flask import Response
    resp = Response("OK", status=200)
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp

@main_bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("main.login"))


@main_bp.route("/", methods=["GET"])
@login_required
def dashboard():
    active_tab = request.args.get("tab", "delivery")
    filter_client_id = request.args.get("client_id", "")
    filter_payment = request.args.get("payment", "")

    clients = Client.query.order_by(Client.name.asc()).all()
    products = Product.query.order_by(Product.name.asc()).all()
    active_products = [p for p in products if p.available]

    query = DeliveryLog.query
    if filter_client_id and filter_client_id.isdigit():
        query = query.filter_by(client_id=int(filter_client_id))
    if filter_payment in ("Da Saldare", "Saldato"):
        query = query.filter_by(payment_status=filter_payment)

    deliveries = query.order_by(DeliveryLog.date.desc(), DeliveryLog.id.desc()).all()

    # Financial totals calculated strictly on the currently filtered deliveries
    total_real_all = sum(d.total_real_amount for d in deliveries)
    total_paid = sum(d.total_real_amount for d in deliveries if d.payment_status == "Saldato")
    total_unpaid = sum(d.total_real_amount for d in deliveries if d.payment_status == "Da Saldare")

    # Per-client subtotals (across all deliveries, or filtered by payment status)
    client_subtotals = []
    for c in clients:
        c_logs = [d for d in deliveries if d.client_id == c.id]
        if c_logs:
            c_tot = sum(d.total_real_amount for d in c_logs)
            c_unpaid = sum(d.total_real_amount for d in c_logs if d.payment_status == "Da Saldare")
            c_paid = sum(d.total_real_amount for d in c_logs if d.payment_status == "Saldato")
            client_subtotals.append({
                "name": c.name,
                "total": c_tot,
                "unpaid": c_unpaid,
                "paid": c_paid
            })

    # Instant WhatsApp DTT copy banner right after logging a delivery
    wa_url = ""
    wa_client_name = ""
    last_id = request.args.get("wa_delivery_id", "")
    if last_id and last_id.isdigit():
        last_delivery = DeliveryLog.query.get(int(last_id))
        if last_delivery and last_delivery.client:
            wa_phone = format_wa_phone(last_delivery.client.phone)
            if wa_phone:
                try:
                    euro_dt = datetime.strptime(last_delivery.date, "%Y-%m-%d").strftime("%d.%m.%Y")
                except ValueError:
                    euro_dt = last_delivery.date
                lines = [f"- {it.product_name}: {it.dtt_kg:.2f} Kg" for it in last_delivery.items if it.dtt_kg > 0]
                msg = (
                    f"*EREDI DI MANZI CATERINA S.N.C. - Copia DTT*\n"
                    f"*Cliente:* {last_delivery.client.name}\n"
                    f"*Luogo di consegna:* {last_delivery.client.address}\n"
                    f"*Data:* {euro_dt}\n"
                    f"*Merce Consegnata (DTT):*\n" + "\n".join(lines)
                )
                wa_url = f"https://wa.me/{wa_phone}?text={urllib.parse.quote(msg)}"
                wa_client_name = last_delivery.client.name

    edit_delivery_obj = None
    edit_items_map = {}
    edit_products = []
    edit_id = request.args.get("edit_id", "")
    if edit_id and edit_id.isdigit():
        edit_delivery_obj = DeliveryLog.query.get(int(edit_id))
        if edit_delivery_obj:
            edit_items_map = {it.product_id: it for it in edit_delivery_obj.items}
            edit_products = [p for p in products if p.available or p.id in edit_items_map]

    return render_template(
        "dashboard.html",
        client_subtotals=client_subtotals,
        edit_delivery_obj=edit_delivery_obj,
        edit_items_map=edit_items_map,
        edit_products=edit_products,
        active_tab=active_tab,
        clients=clients,
        products=products,
        active_products=active_products,
        deliveries=deliveries,
        today_iso=date.today().strftime("%Y-%m-%d"),
        current_year=date.today().year,
        current_month=date.today().month,
        filter_client_id=filter_client_id,
        filter_payment=filter_payment,
        total_real_all=total_real_all,
        total_paid=total_paid,
        total_unpaid=total_unpaid,
        wa_url=wa_url,
        wa_client_name=wa_client_name
    )
@main_bp.route("/delivery/add", methods=["POST"])
@login_required
def add_delivery():
    client_id = request.form.get("client_id", "")
    delivery_date = request.form.get("delivery_date") or date.today().strftime("%Y-%m-%d")
    notes = request.form.get("notes", "").strip()

    if not client_id.isdigit():
        flash("Seleziona un cliente valido.", "danger")
        return redirect(url_for("main.dashboard", tab="delivery"))

    client = Client.query.get_or_404(int(client_id))
    products = Product.query.filter_by(available=True).all()

    items_to_add = []
    total_real_amount = 0.0

    for prod in products:
        raw_real = request.form.get(f"real_kg_{prod.id}", "").strip().replace(",", ".")
        raw_dtt = request.form.get(f"dtt_kg_{prod.id}", "").strip().replace(",", ".")

        real_kg = float(raw_real) if raw_real else 0.0
        # If DTT Kg is left blank while Real Kg is entered, default DTT Kg to Real Kg
        dtt_kg = float(raw_dtt) if raw_dtt != "" else real_kg

        if real_kg > 0 or dtt_kg > 0:
            unit_price = prod.get_price_for_category(client.category)
            line_total = round(real_kg * unit_price, 2)
            total_real_amount += line_total
            items_to_add.append(
                DeliveryItem(
                    product_id=prod.id,
                    product_name=prod.name,
                    dtt_group=prod.dtt_group,
                    real_kg=real_kg,
                    dtt_kg=dtt_kg,
                    unit_price=unit_price,
                    line_total=line_total
                )
            )

    if not items_to_add:
        flash("Inserisci almeno una quantità (Kg Reali o Kg DTT).", "danger")
        return redirect(url_for("main.dashboard", tab="delivery"))

    count_today = DeliveryLog.query.filter_by(date=delivery_date).count()
    date_tag = datetime.strptime(delivery_date, "%Y-%m-%d").strftime("%d.%m.%Y")
    code = f"DTT-{date_tag}-{count_today + 1:03d}"

    new_log = DeliveryLog(
        code=code,
        client_id=client.id,
        date=delivery_date,
        status="Consegnato",
        payment_status="Da Saldare",
        total_real_amount=round(total_real_amount, 2),
        notes=notes
    )
    new_log.items = items_to_add
    db.session.add(new_log)
    db.session.commit()

    flash(f"Consegna {code} registrata per {client.name} (€ {total_real_amount:.2f} reali).", "success")
    return redirect(url_for("main.dashboard", tab="delivery", wa_delivery_id=new_log.id))


@main_bp.route("/delivery/pay/<int:delivery_id>", methods=["POST"])
@login_required
def mark_paid(delivery_id):
    log = DeliveryLog.query.get_or_404(delivery_id)
    log.payment_status = "Saldato"
    db.session.commit()
    flash(f"Consegna {log.code} segnata come Saldato.", "success")
    return ledger_redirect()


@main_bp.route("/delivery/delete/<int:delivery_id>", methods=["POST"])
@login_required
def delete_delivery(delivery_id):
    log = DeliveryLog.query.get_or_404(delivery_id)
    db.session.delete(log)
    db.session.commit()
    flash(f"Consegna {log.code} eliminata.", "warning")
    return ledger_redirect()

# ================= CLIENT MANAGEMENT =================
@main_bp.route("/client/add", methods=["POST"])
@login_required
def add_client():
    name = request.form.get("name", "").strip()
    phone = request.form.get("phone", "").strip()
    address = request.form.get("address", "").strip()
    category = request.form.get("category", "Ristorante").strip()

    if not name:
        flash("Il nome del cliente è obbligatorio.", "danger")
        return redirect(url_for("main.dashboard", tab="clients"))

    db.session.add(Client(name=name, phone=phone, address=address, category=category))
    db.session.commit()
    flash(f"Cliente '{name}' aggiunto.", "success")
    return redirect(url_for("main.dashboard", tab="clients"))


@main_bp.route("/client/update/<int:client_id>", methods=["POST"])
@login_required
def update_client(client_id):
    client = Client.query.get_or_404(client_id)
    client.name = request.form.get("name", client.name).strip()
    client.phone = request.form.get("phone", "").strip()
    client.address = request.form.get("address", "").strip()
    client.category = request.form.get("category", client.category).strip()
    db.session.commit()
    flash(f"Dati di '{client.name}' aggiornati.", "success")
    return redirect(url_for("main.dashboard", tab="clients"))


@main_bp.route("/client/delete/<int:client_id>", methods=["POST"])
@login_required
def delete_client(client_id):
    client = Client.query.get_or_404(client_id)
    db.session.delete(client)
    db.session.commit()
    flash(f"Cliente '{client.name}' eliminato.", "warning")
    return redirect(url_for("main.dashboard", tab="clients"))

@main_bp.route("/delivery/edit/<int:delivery_id>", methods=["POST"])
@login_required
def edit_delivery(delivery_id):
    log = DeliveryLog.query.get_or_404(delivery_id)
    new_client_id = request.form.get("client_id", "").strip()
    new_date = request.form.get("delivery_date", "").strip()
    new_payment = request.form.get("payment_status", log.payment_status).strip()
    new_notes = request.form.get("notes", "").strip()

    if new_client_id.isdigit():
        client = Client.query.get_or_404(int(new_client_id))
        client_changed = (client.id != log.client_id)
        log.client_id = client.id
    else:
        client = log.client
        client_changed = False

    if new_date:
        log.date = new_date
    if new_payment in ("Da Saldare", "Saldato"):
        log.payment_status = new_payment
    log.notes = new_notes

    existing_by_prod = {it.product_id: it for it in log.items}
    all_products = Product.query.order_by(Product.name.asc()).all()

    updated_items = []
    total_real_amount = 0.0

    for prod in all_products:
        existing_it = existing_by_prod.get(prod.id)
        if not prod.available and not existing_it:
            continue

        raw_real = request.form.get(f"real_kg_{prod.id}", "").strip().replace(",", ".")
        raw_dtt = request.form.get(f"dtt_kg_{prod.id}", "").strip().replace(",", ".")

        real_kg = float(raw_real) if raw_real else 0.0
        dtt_kg = float(raw_dtt) if raw_dtt != "" else real_kg

        if real_kg > 0 or dtt_kg > 0:
            unit_price = (
                existing_it.unit_price
                if (existing_it and not client_changed)
                else prod.get_price_for_category(client.category)
            )
            line_total = round(real_kg * unit_price, 2)
            total_real_amount += line_total
            updated_items.append(
                DeliveryItem(
                    product_id=prod.id,
                    product_name=prod.name,
                    dtt_group=prod.dtt_group,
                    real_kg=real_kg,
                    dtt_kg=dtt_kg,
                    unit_price=unit_price,
                    line_total=line_total,
                )
            )

    if not updated_items:
        flash("Mantieni almeno un prodotto con quantità maggiore di 0.", "danger")
        return ledger_redirect({"edit_id": log.id})

    log.items.clear()
    log.items.extend(updated_items)
    log.total_real_amount = round(total_real_amount, 2)
    db.session.commit()

    flash(f"Consegna {log.code} aggiornata (€ {log.total_real_amount:.2f} reali).", "success")
    return ledger_redirect()


@main_bp.route("/client/bulk-import", methods=["POST"])
@login_required
def bulk_import_clients():
    import csv
    import io

    raw_text = ""
    uploaded = request.files.get("clients_file")
    if uploaded and uploaded.filename:
        raw_text = uploaded.read().decode("utf-8-sig", errors="replace")
    else:
        raw_text = request.form.get("clients_text", "")

    raw_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    if not raw_lines:
        flash("Incolla almeno una riga o carica un file CSV.", "warning")
        return redirect(url_for("main.dashboard", tab="clients"))

    lines = []
    for ln in raw_lines:
        if len(ln) >= 2 and ln.startswith('"') and ln.endswith('"'):
            inner = ln[1:-1].replace('""', '"')
            if ";" in inner or "," in inner:
                ln = inner
        lines.append(ln)

    delimiter = ";" if lines[0].count(";") >= lines[0].count(",") else ","
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)

    valid_categories = {"ristorante": "Ristorante", "alimentari": "Alimentari", "special": "Special"}
    added = 0
    skipped = 0

    for idx, row in enumerate(reader):
        if not row or not row[0].strip():
            continue
        name = row[0].strip()
        if idx == 0 and name.lower() in ("nome", "name", "ragione sociale", "cliente"):
            continue

        phone = row[1].strip() if len(row) > 1 else ""
        address = row[2].strip() if len(row) > 2 else ""
        raw_cat = row[3].strip().lower() if len(row) > 3 else ""
        category = valid_categories.get(raw_cat, "Ristorante")

        duplicate = Client.query.filter(
            db.func.lower(Client.name) == name.lower(),
            db.func.lower(Client.address) == address.lower(),
        ).first()
        if duplicate:
            skipped += 1
            continue

        db.session.add(Client(name=name, phone=phone, address=address, category=category))
        added += 1

    db.session.commit()
    flash(f"Importazione completata: {added} clienti aggiunti, {skipped} già presenti.", "success")
    return redirect(url_for("main.dashboard", tab="clients"))

@main_bp.route("/client/csv-template", methods=["GET"])
@login_required
def download_clients_csv_template():
    csv_content = (
        "\ufeff"
        "Nome;Telefono;Luogo di Consegna;Categoria\n"
        "Ristorante Da Mario;3331234567;Via Roma 10, Maiori (SA);Ristorante\n"
        "Alimentari La Piazza;3387654321;Corso Reginna 45, Maiori (SA);Alimentari\n"
    )
    return Response(
        csv_content,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=modello_clienti_mozzapp.csv"},
    )

# ================= PRODUCT LIST MANAGEMENT =================
@main_bp.route("/product/add", methods=["POST"])
@login_required
def add_product():
    name = request.form.get("name", "").strip()
    p_rist = float(request.form.get("price_ristorante", "0").replace(",", ".") or 0)
    p_alim = float(request.form.get("price_alimentari", "0").replace(",", ".") or 0)
    p_spec = float(request.form.get("price_special", "0").replace(",", ".") or 0)
    dtt_group = request.form.get("dtt_group", "G1")

    if not name:
        flash("Inserisci il nome del prodotto.", "danger")
        return redirect(url_for("main.dashboard", tab="products"))

    if Product.query.filter_by(name=name).first():
        flash("Esiste già un prodotto con questo nome.", "danger")
        return redirect(url_for("main.dashboard", tab="products"))

    db.session.add(Product(
        name=name,
        price_ristorante=p_rist,
        price_alimentari=p_alim,
        price_special=p_spec,
        dtt_group=dtt_group,
        available=True
    ))
    db.session.commit()
    flash(f"Prodotto '{name}' aggiunto al listino.", "success")
    return redirect(url_for("main.dashboard", tab="products"))


@main_bp.route("/product/save-all", methods=["POST"])
@login_required
def save_all_products():
    products = Product.query.all()
    for p in products:
        new_name = request.form.get(f"name_{p.id}", "").strip()
        if new_name:
            p.name = new_name
        p.price_ristorante = float(request.form.get(f"rist_{p.id}", "0").replace(",", ".") or 0)
        p.price_alimentari = float(request.form.get(f"alim_{p.id}", "0").replace(",", ".") or 0)
        p.price_special = float(request.form.get(f"spec_{p.id}", "0").replace(",", ".") or 0)
        p.dtt_group = request.form.get(f"group_{p.id}", p.dtt_group)
        p.available = (request.form.get(f"avail_{p.id}") == "1")
    db.session.commit()
    flash("Listino prodotti aggiornato con successo!", "success")
    return redirect(url_for("main.dashboard", tab="products"))


@main_bp.route("/product/delete/<int:product_id>", methods=["POST"])
@login_required
def delete_product(product_id):
    prod = Product.query.get_or_404(product_id)
    db.session.delete(prod)
    db.session.commit()
    flash(f"Prodotto '{prod.name}' rimosso dal listino.", "warning")
    return redirect(url_for("main.dashboard", tab="products"))
# ================= OFFICIAL MONTHLY DTT FORM & WHATSAPP =================
@main_bp.route("/dtt/print", methods=["GET"])
@login_required
def print_dtt():
    from datetime import timedelta

    client_id = request.args.get("client_id", "")
    year = int(request.args.get("year", date.today().year))
    month = int(request.args.get("month", date.today().month))
    doc_number = request.args.get("doc_number", "").strip()
    plate = request.args.get("plate", "FM 119 NV").strip()

    if not client_id.isdigit():
        flash("Seleziona un cliente per generare il modello DTT.", "warning")
        return redirect(url_for("main.dashboard", tab="dtt"))

    client = Client.query.get_or_404(int(client_id))
    italian_months = [
        "", "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
        "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"
    ]
    month_name = italian_months[month] if 1 <= month <= 12 else str(month)
    _, num_days = calendar.monthrange(year, month)
    month_prefix = f"{year:04d}-{month:02d}-"

    logs = DeliveryLog.query.filter(
        DeliveryLog.client_id == client.id,
        DeliveryLog.date.startswith(month_prefix)
    ).all()

    daily_map = {d: {"g1": 0.0, "g2": 0.0} for d in range(1, 32)}
    for log in logs:
        try:
            day_num = int(log.date.split("-")[2])
        except Exception:
            continue
        if day_num not in daily_map:
            continue
        for item in log.items:
            if item.dtt_group == "G2":
                daily_map[day_num]["g2"] += item.dtt_kg
            else:
                daily_map[day_num]["g1"] += item.dtt_kg

    g1_names = [p.name.upper() for p in Product.query.filter_by(dtt_group="G1").all()]
    g2_names = [p.name.upper() for p in Product.query.filter_by(dtt_group="G2").all()]
    g1_title = " / ".join(g1_names) if g1_names else "FIOR DI LATTE / PROVOLA"
    g2_title = " / ".join(g2_names) if g2_names else "RICOTTA"

    rows = []
    tot_g1 = 0.0
    tot_g2 = 0.0

    for d in range(1, 32):
        g1_v = daily_map[d]["g1"] if d <= num_days else 0.0
        g2_v = daily_map[d]["g2"] if d <= num_days else 0.0
        has_delivery = (g1_v > 0 or g2_v > 0)

        lotto_str = ""
        row_plate = ""
        if has_delivery and d <= num_days:
            lotto_date = date(year, month, d) + timedelta(days=5)
            lotto_str = lotto_date.strftime("%d.%m.%Y")
            row_plate = plate

        tot_g1 += g1_v
        tot_g2 += g2_v
        rows.append({
            "day": d,
            "g1": f"{g1_v:.2f}".replace(".", ",") if g1_v > 0 else "",
            "g2": f"{g2_v:.2f}".replace(".", ",") if g2_v > 0 else "",
            "lotto": lotto_str,
            "plate": row_plate
        })

    wa_phone = format_wa_phone(client.phone)
    wa_chat_url = ""
    if wa_phone:
        wa_msg = f"Salve {client.name}, in allegato copia Nota di Consegna DTT N.{doc_number} ({month_name} {year}) - Eredi di Manzi Caterina S.N.C."
        wa_chat_url = f"https://wa.me/{wa_phone}?text={urllib.parse.quote(wa_msg)}"

    pdf_filename = f"DTT_{doc_number}_{client.name.replace(' ', '_')}_{month_name}_{year}.pdf"

    return render_template(
        "dtt_print.html",
        client=client,
        month=month,
        month_name=month_name,
        year=year,
        doc_number=doc_number,
        plate=plate,
        g1_title=g1_title,
        g2_title=g2_title,
        rows=rows,
        tot_g1=f"{tot_g1:.2f}".replace(".", ","),
        tot_g2=f"{tot_g2:.2f}".replace(".", ","),
        wa_chat_url=wa_chat_url,
        pdf_filename=pdf_filename
    )
# ================= DATABASE JSON BACKUP & RESTORE =================
@main_bp.route("/database/backup", methods=["GET"])
@login_required
def export_backup():
    import json
    from flask import Response

    try:
        payload = {
            "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "clients": [
                {
                    "id": c.id,
                    "name": c.name,
                    "phone": c.phone,
                    "address": c.address,
                    "category": c.category
                }
                for c in Client.query.all()
            ],
            "products": [
                {
                    "id": p.id,
                    "name": p.name,
                    "price_ristorante": p.price_ristorante,
                    "price_alimentari": p.price_alimentari,
                    "price_special": p.price_special,
                    "dtt_group": p.dtt_group,
                    "available": p.available
                }
                for p in Product.query.all()
            ],
            "deliveries": [
                {
                    "code": d.code,
                    "client_id": d.client_id,
                    "date": d.date,
                    "status": d.status,
                    "payment_status": d.payment_status,
                    "total_real_amount": d.total_real_amount,
                    "notes": d.notes,
                    "items": [
                        {
                            "product_id": it.product_id,
                            "product_name": it.product_name,
                            "dtt_group": it.dtt_group,
                            "real_kg": it.real_kg,
                            "dtt_kg": it.dtt_kg,
                            "unit_price": it.unit_price,
                            "line_total": it.line_total
                        }
                        for it in d.items
                    ]
                }
                for d in DeliveryLog.query.all()
            ]
        }

        filename = f"Vicedomini_DTT_Backup_{datetime.now().strftime('%d_%m_%Y_%H%M')}.json"
        return Response(
            json.dumps(payload, indent=2, ensure_ascii=False),
            mimetype="application/json",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )
    except Exception as e:
        flash(f"Errore durante il backup: {str(e)}", "danger")
        return redirect(url_for("main.dashboard", tab="products"))


@main_bp.route("/database/restore", methods=["POST"])
@login_required
def restore_backup():
    import json

    uploaded = request.files.get("backup_file")
    if not uploaded or not uploaded.filename.endswith(".json"):
        flash("Seleziona un file di backup valido (.json).", "danger")
        return redirect(url_for("main.dashboard", tab="products"))

    try:
        data = json.load(uploaded)

        # 1. Restore Clients & map old IDs to new IDs
        client_id_map = {}
        for c_data in data.get("clients", []):
            existing = Client.query.filter_by(name=c_data["name"], address=c_data.get("address", "")).first()
            if existing:
                client_id_map[c_data["id"]] = existing.id
            else:
                new_c = Client(
                    name=c_data["name"],
                    phone=c_data.get("phone", ""),
                    address=c_data.get("address", ""),
                    category=c_data.get("category", "Ristorante")
                )
                db.session.add(new_c)
                db.session.flush()
                client_id_map[c_data["id"]] = new_c.id

        # 2. Restore Products & map old IDs to new IDs
        product_id_map = {}
        for p_data in data.get("products", []):
            existing_p = Product.query.filter_by(name=p_data["name"]).first()
            if existing_p:
                product_id_map[p_data["id"]] = existing_p.id
            else:
                new_p = Product(
                    name=p_data["name"],
                    price_ristorante=p_data.get("price_ristorante", 0.0),
                    price_alimentari=p_data.get("price_alimentari", 0.0),
                    price_special=p_data.get("price_special", 0.0),
                    dtt_group=p_data.get("dtt_group", "G1"),
                    available=p_data.get("available", True)
                )
                db.session.add(new_p)
                db.session.flush()
                product_id_map[p_data["id"]] = new_p.id

        # 3. Restore Deliveries & Line Items (skip duplicates by code)
        restored_count = 0
        fallback_product = Product.query.first()
        for d_data in data.get("deliveries", []):
            if DeliveryLog.query.filter_by(code=d_data["code"]).first():
                continue
            mapped_client_id = client_id_map.get(d_data.get("client_id"))
            if not mapped_client_id:
                continue

            new_items = []
            for it in d_data.get("items", []):
                mapped_prod_id = product_id_map.get(it.get("product_id")) or (fallback_product.id if fallback_product else 1)
                new_items.append(
                    DeliveryItem(
                        product_id=mapped_prod_id,
                        product_name=it.get("product_name", "Prodotto"),
                        dtt_group=it.get("dtt_group", "G1"),
                        real_kg=it.get("real_kg", 0.0),
                        dtt_kg=it.get("dtt_kg", 0.0),
                        unit_price=it.get("unit_price", 0.0),
                        line_total=it.get("line_total", 0.0)
                    )
                )

            new_log = DeliveryLog(
                code=d_data["code"],
                client_id=mapped_client_id,
                date=d_data["date"],
                status=d_data.get("status", "Consegnato"),
                payment_status=d_data.get("payment_status", "Da Saldare"),
                total_real_amount=d_data.get("total_real_amount", 0.0),
                notes=d_data.get("notes", ""),
                items=new_items
            )
            db.session.add(new_log)
            restored_count += 1

        db.session.commit()
        flash(f"Ripristino completato! Importate {restored_count} consegne e sincronizzati clienti e listino.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Errore durante il ripristino: {str(e)}", "danger")

    return redirect(url_for("main.dashboard", tab="products"))
# ================= SERVER-SIDE OFFICIAL DTT PDF GENERATOR =================
@main_bp.route("/dtt/pdf", methods=["GET"])
@login_required
def download_dtt_pdf():
    from datetime import timedelta
    from flask import Response
    from fpdf import FPDF

    client_id = request.args.get("client_id", "")
    year = int(request.args.get("year", date.today().year))
    month = int(request.args.get("month", date.today().month))
    doc_number = request.args.get("doc_number", "").strip()
    plate = request.args.get("plate", "FM 119 NV").strip()

    client = Client.query.get_or_404(int(client_id))
    italian_months = [
        "", "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
        "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"
    ]
    month_name = italian_months[month] if 1 <= month <= 12 else str(month)
    _, num_days = calendar.monthrange(year, month)
    month_prefix = f"{year:04d}-{month:02d}-"

    logs = DeliveryLog.query.filter(
        DeliveryLog.client_id == client.id,
        DeliveryLog.date.startswith(month_prefix)
    ).all()

    daily_map = {d: {"g1": 0.0, "g2": 0.0} for d in range(1, 32)}
    for log in logs:
        try:
            day_num = int(log.date.split("-")[2])
            if day_num in daily_map:
                for item in log.items:
                    if item.dtt_group == "G2":
                        daily_map[day_num]["g2"] += item.dtt_kg
                    else:
                        daily_map[day_num]["g1"] += item.dtt_kg
        except Exception:
            continue

    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=False)
    pdf.add_page()
    pdf.set_margins(10, 8, 10)

    # Header Box
    pdf.set_xy(10, 8)
    pdf.set_font("Helvetica", "B", 9)
    pdf.multi_cell(80, 4.2,
        "EREDI DI MANZI CATERINA S.N.C\n"
        "Di Vicedomini Mario & C.\n"
        "Via C. Di Lieto 28 Fraz. Cesarano\n"
        "84010 TRAMONTI (SA)\n"
        "P.IVA 05866080657  C.F. 05866080657\n"
        "Tel & Fax 089.876985",
        border=1,
        align="L"
    )

    pdf.set_xy(90, 8)
    pdf.set_font("Helvetica", "B", 8)
    pdf.cell(110, 12.6, "NOTA DI CONSEGNA TENTATA VENDITA (D.P.R.472 del 14.08.1996)", border=1, align="C")
    pdf.set_xy(90, 20.6)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(110, 12.6, f"Mese di {month_name}          Anno {year}          N.{doc_number}", border=1, align="C")

    # Client Boxes
    pdf.set_xy(10, 33.2)
    pdf.set_font("Helvetica", "", 8)
    pdf.cell(190, 4.5, " Cessionario: ditta, dipendenza, domicilio o residenza", border="LTR", ln=1)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(190, 5.5, f" {client.name}", border="LBR", ln=1)

    pdf.set_font("Helvetica", "", 8)
    pdf.cell(190, 4.5, " Luogo di consegna", border="LTR", ln=1)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(190, 5.5, f" {client.address}", border="LBR", ln=1)

    # Table Header
    y_tbl = pdf.get_y()
    pdf.set_font("Helvetica", "B", 8)
    pdf.set_xy(10, y_tbl)
    pdf.cell(14, 15, "GIORNO", border=1, align="C")

    pdf.set_xy(24, y_tbl)
    pdf.cell(48, 5, "FIOR DI LATTE / PROVOLA", border=1, align="C")
    pdf.set_xy(24, y_tbl + 5)
    pdf.cell(48, 5, "QUANTITA'/Kg", border=1, align="C")
    pdf.set_xy(24, y_tbl + 10)
    for sub in ("Cons.", "Rest.", "Sost."):
        pdf.cell(16, 5, sub, border=1, align="C")

    pdf.set_xy(72, y_tbl)
    pdf.cell(48, 5, "RICOTTA", border=1, align="C")
    pdf.set_xy(72, y_tbl + 5)
    pdf.cell(48, 5, "QUANTITA'/Kg", border=1, align="C")
    pdf.set_xy(72, y_tbl + 10)
    for sub in ("Cons.", "Rest.", "Sost."):
        pdf.cell(16, 5, sub, border=1, align="C")

    pdf.set_xy(120, y_tbl)
    pdf.cell(26, 10, "Lotto", border=1, align="C")
    pdf.set_xy(120, y_tbl + 10)
    pdf.cell(26, 5, "Numero", border=1, align="C")

    pdf.set_xy(146, y_tbl)
    pdf.cell(24, 15, "Targa", border=1, align="C")
    pdf.set_xy(170, y_tbl)
    pdf.cell(30, 15, "Firma", border=1, align="C")

    # 31 Daily Rows
    pdf.set_y(y_tbl + 15)
    tot_g1, tot_g2 = 0.0, 0.0
    for d in range(1, 32):
        g1_v = daily_map[d]["g1"] if d <= num_days else 0.0
        g2_v = daily_map[d]["g2"] if d <= num_days else 0.0
        has_deliv = (g1_v > 0 or g2_v > 0)
        tot_g1 += g1_v
        tot_g2 += g2_v

        lotto_str = (date(year, month, d) + timedelta(days=5)).strftime("%d.%m.%Y") if (has_deliv and d <= num_days) else ""
        row_plate = plate if has_deliv else ""

        pdf.set_font("Helvetica", "B", 8)
        pdf.cell(14, 6.4, str(d), border=1, align="C")
        pdf.cell(16, 6.4, f"{g1_v:.2f}".replace(".", ",") if g1_v > 0 else "", border=1, align="C")
        pdf.cell(16, 6.4, "", border=1, align="C")
        pdf.cell(16, 6.4, "", border=1, align="C")
        pdf.cell(16, 6.4, f"{g2_v:.2f}".replace(".", ",") if g2_v > 0 else "", border=1, align="C")
        pdf.cell(16, 6.4, "", border=1, align="C")
        pdf.cell(16, 6.4, "", border=1, align="C")
        pdf.cell(26, 6.4, lotto_str, border=1, align="C")
        pdf.cell(24, 6.4, row_plate, border=1, align="C")
        pdf.cell(30, 6.4, "", border=1, align="C")
        pdf.ln()

    # Totals Row
    pdf.set_font("Helvetica", "B", 8.5)
    pdf.cell(14, 7, "Totale", border=1, align="C")
    pdf.cell(16, 7, f"{tot_g1:.2f}".replace(".", ","), border=1, align="C")
    pdf.cell(16, 7, "", border=1)
    pdf.cell(16, 7, "", border=1)
    pdf.cell(16, 7, f"{tot_g2:.2f}".replace(".", ","), border=1, align="C")
    pdf.cell(16, 7, "", border=1)
    pdf.cell(16, 7, "", border=1)
    pdf.cell(26, 7, "", border=1)
    pdf.cell(24, 7, "", border=1)
    pdf.cell(30, 7, "", border=1)

    pdf_bytes = bytes(pdf.output())
    filename = f"DTT_{doc_number}_{client.name.replace(' ', '_')}_{month_name}_{year}.pdf"
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"inline; filename={filename}"}
    )

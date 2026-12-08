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

    # Financial totals calculated strictly on Real Delivered Kg
    all_logs = DeliveryLog.query.all()
    total_real_all = sum(d.total_real_amount for d in all_logs)
    total_paid = sum(d.total_real_amount for d in all_logs if d.payment_status == "Saldato")
    total_unpaid = sum(d.total_real_amount for d in all_logs if d.payment_status == "Da Saldare")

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

    return render_template(
        "dashboard.html",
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
    return redirect(url_for("main.dashboard", tab="ledger"))


@main_bp.route("/delivery/delete/<int:delivery_id>", methods=["POST"])
@login_required
def delete_delivery(delivery_id):
    log = DeliveryLog.query.get_or_404(delivery_id)
    db.session.delete(log)
    db.session.commit()
    flash(f"Consegna {log.code} eliminata.", "warning")
    return redirect(url_for("main.dashboard", tab="ledger"))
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
    client_id = request.args.get("client_id", "")
    year = int(request.args.get("year", date.today().year))
    month = int(request.args.get("month", date.today().month))
    doc_number = request.args.get("doc_number", "107").strip()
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

    # Populate 31 days strictly using DTT declared Kg (dtt_kg)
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
    daily_summary_lines = []

    for d in range(1, 32):
        g1_v = daily_map[d]["g1"] if d <= num_days else 0.0
        g2_v = daily_map[d]["g2"] if d <= num_days else 0.0
        tot_g1 += g1_v
        tot_g2 += g2_v
        rows.append({
            "day": d,
            "g1": f"{g1_v:.2f}".replace(".", ",") if g1_v > 0 else "",
            "g2": f"{g2_v:.2f}".replace(".", ",") if g2_v > 0 else "",
            "plate": plate if d == 1 else ""
        })
        if g1_v > 0 or g2_v > 0:
            parts = []
            if g1_v > 0:
                parts.append(f"{g1_title}: {g1_v:.2f} Kg")
            if g2_v > 0:
                parts.append(f"{g2_title}: {g2_v:.2f} Kg")
            daily_summary_lines.append(f"• {d:02d}/{month:02d}/{year}: " + " | ".join(parts))

    # Build WhatsApp direct link for sending DTT copy
    wa_dtt_url = ""
    wa_phone = format_wa_phone(client.phone)
    if wa_phone:
        days_block = "\n".join(daily_summary_lines) if daily_summary_lines else "Nessuna consegna registrata."
        wa_message = (
            f"*EREDI DI MANZI CATERINA S.N.C.*\n"
            f"*NOTA DI CONSEGNA TENTATA VENDITA (D.P.R. 472/96)*\n"
            f"*Mese:* {month_name} {year} {('N.' + doc_number) if doc_number else ''}\n"
            f"*Cliente:* {client.name}\n"
            f"*Luogo di consegna:* {client.address}\n\n"
            f"*Riepilogo Consegne (Kg):*\n{days_block}\n\n"
            f"*Totale {g1_title}:* {tot_g1:.2f} Kg\n"
            f"*Totale {g2_title}:* {tot_g2:.2f} Kg"
        )
        wa_dtt_url = f"https://wa.me/{wa_phone}?text={urllib.parse.quote(wa_message)}"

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
        wa_dtt_url=wa_dtt_url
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

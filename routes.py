import calendar
import urllib.parse
from datetime import datetime, date
from functools import wraps
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, current_app
from extensions import db
from models import Client, Product, DeliveryLog, DeliveryItem

main_bp = Blueprint("main_bp", __name__)


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("main_bp.login"))
        return f(*args, **kwargs)
    return decorated


@main_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "").strip()
        if phone == current_app.config["ADMIN_PHONE"] and password == current_app.config["ADMIN_PASSWORD"]:
            session.permanent = True
            session["logged_in"] = True
            session["admin_name"] = current_app.config["ADMIN_NAME"]
            return redirect(url_for("main_bp.dashboard"))
        flash("Credenziali non valide.", "danger")
    return render_template("login.html")


@main_bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("main_bp.login"))


@main_bp.route("/", methods=["GET"])
@login_required
def dashboard():
    active_tab = request.args.get("tab", "deliveries")
    filter_client_id = request.args.get("client_id", "")
    filter_payment = request.args.get("payment_status", "")
    filter_date_from = request.args.get("date_from", "")
    filter_date_to = request.args.get("date_to", "")

    clients = Client.query.order_by(Client.name.asc()).all()
    products = Product.query.order_by(Product.name.asc()).all()

    query = DeliveryLog.query
    if filter_client_id and filter_client_id.isdigit():
        query = query.filter_by(client_id=int(filter_client_id))
    if filter_payment:
        query = query.filter_by(payment_status=filter_payment)
    if filter_date_from:
        query = query.filter(DeliveryLog.date >= filter_date_from)
    if filter_date_to:
        query = query.filter(DeliveryLog.date <= filter_date_to)

    deliveries = query.order_by(DeliveryLog.date.desc(), DeliveryLog.id.desc()).all()

    # Financial totals calculated strictly on Real Delivered Kg
    all_logs = DeliveryLog.query.all()
    total_real_all = sum(d.total_real_amount for d in all_logs)
    total_paid = sum(d.total_real_amount for d in all_logs if d.payment_status == "Saldato")
    total_unpaid = sum(d.total_real_amount for d in all_logs if d.payment_status == "Da Saldare")

    # Summary totals across filtered view (Real Kg vs DDT Kg)
    filtered_real_kg = 0.0
    filtered_dtt_kg = 0.0
    filtered_amount = 0.0
    for d in deliveries:
        filtered_amount += d.total_real_amount
        for item in d.items:
            filtered_real_kg += item.real_kg
            filtered_dtt_kg += item.dtt_kg

    return render_template(
        "dashboard.html",
        active_tab=active_tab,
        clients=clients,
        products=products,
        deliveries=deliveries,
        today_iso=date.today().strftime("%Y-%m-%d"),
        filter_client_id=filter_client_id,
        filter_payment=filter_payment,
        filter_date_from=filter_date_from,
        filter_date_to=filter_date_to,
        total_real_all=total_real_all,
        total_paid=total_paid,
        total_unpaid=total_unpaid,
        filtered_real_kg=filtered_real_kg,
        filtered_dtt_kg=filtered_dtt_kg,
        filtered_amount=filtered_amount
    )
@main_bp.route("/delivery/add", methods=["POST"])
@login_required
def add_delivery():
    client_id = request.form.get("client_id", "")
    delivery_date = request.form.get("delivery_date") or date.today().strftime("%Y-%m-%d")
    notes = request.form.get("notes", "").strip()

    if not client_id.isdigit():
        flash("Seleziona un cliente valido.", "danger")
        return redirect(url_for("main_bp.dashboard", tab="deliveries"))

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
        return redirect(url_for("main_bp.dashboard", tab="deliveries"))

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
    return redirect(url_for("main_bp.dashboard", tab="deliveries"))


@main_bp.route("/delivery/toggle-paid/<int:delivery_id>", methods=["POST"])
@login_required
def toggle_paid(delivery_id):
    log = DeliveryLog.query.get_or_404(delivery_id)
    log.payment_status = "Saldato" if log.payment_status == "Da Saldare" else "Da Saldare"
    db.session.commit()
    flash(f"Stato pagamento {log.code} aggiornato: {log.payment_status}.", "success")
    return redirect(url_for("main_bp.dashboard", tab="deliveries"))


@main_bp.route("/delivery/delete/<int:delivery_id>", methods=["POST"])
@login_required
def delete_delivery(delivery_id):
    log = DeliveryLog.query.get_or_404(delivery_id)
    db.session.delete(log)
    db.session.commit()
    flash(f"Consegna {log.code} eliminata.", "warning")
    return redirect(url_for("main_bp.dashboard", tab="deliveries"))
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
        return redirect(url_for("main_bp.dashboard", tab="clients"))

    db.session.add(Client(name=name, phone=phone, address=address, category=category))
    db.session.commit()
    flash(f"Cliente '{name}' aggiunto.", "success")
    return redirect(url_for("main_bp.dashboard", tab="clients"))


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
    return redirect(url_for("main_bp.dashboard", tab="clients"))


@main_bp.route("/client/delete/<int:client_id>", methods=["POST"])
@login_required
def delete_client(client_id):
    client = Client.query.get_or_404(client_id)
    db.session.delete(client)
    db.session.commit()
    flash(f"Cliente '{client.name}' eliminato.", "warning")
    return redirect(url_for("main_bp.dashboard", tab="clients"))


# ================= PRODUCT LIST MANAGEMENT =================
@main_bp.route("/product/add", methods=["POST"])
@login_required
def add_product():
    name = request.form.get("name", "").strip()
    p_rist = float(request.form.get("price_ristorante", 0) or 0)
    p_alim = float(request.form.get("price_alimentari", 0) or 0)
    p_spec = float(request.form.get("price_special", 0) or 0)
    dtt_group = request.form.get("dtt_group", "G1")

    if not name:
        flash("Inserisci il nome del prodotto.", "danger")
        return redirect(url_for("main_bp.dashboard", tab="products"))

    if Product.query.filter_by(name=name).first():
        flash("Esiste già un prodotto con questo nome.", "danger")
        return redirect(url_for("main_bp.dashboard", tab="products"))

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
    return redirect(url_for("main_bp.dashboard", tab="products"))


@main_bp.route("/product/save-all", methods=["POST"])
@login_required
def save_all_products():
    products = Product.query.all()
    for p in products:
        new_name = request.form.get(f"name_{p.id}", "").strip()
        if new_name:
            p.name = new_name
        p.price_ristorante = float(request.form.get(f"rist_{p.id}", 0) or 0)
        p.price_alimentari = float(request.form.get(f"alim_{p.id}", 0) or 0)
        p.price_special = float(request.form.get(f"spec_{p.id}", 0) or 0)
        p.dtt_group = request.form.get(f"group_{p.id}", p.dtt_group)
        p.available = (request.form.get(f"avail_{p.id}") == "1")
    db.session.commit()
    flash("Listino prodotti aggiornato con successo!", "success")
    return redirect(url_for("main_bp.dashboard", tab="products"))


@main_bp.route("/product/delete/<int:product_id>", methods=["POST"])
@login_required
def delete_product(product_id):
    prod = Product.query.get_or_404(product_id)
    db.session.delete(prod)
    db.session.commit()
    flash(f"Prodotto '{prod.name}' rimosso dal listino.", "warning")
    return redirect(url_for("main_bp.dashboard", tab="products"))


# ================= OFFICIAL MONTHLY DTT FORM & WHATSAPP =================
@main_bp.route("/dtt/print", methods=["GET"])
@login_required
def dtt_print():
    client_id = request.args.get("client_id", "")
    year = int(request.args.get("year", date.today().year))
    month = int(request.args.get("month", date.today().month))
    doc_number = request.args.get("doc_number", "").strip()
    plate = request.args.get("plate", "FM 119 NV").strip()

    if not client_id.isdigit():
        flash("Seleziona un cliente per generare il modello DTT.", "warning")
        return redirect(url_for("main_bp.dashboard", tab="dtt"))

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
                parts.append(f"Fior di Latte/Provola: {g1_v:.2f} Kg")
            if g2_v > 0:
                parts.append(f"Ricotta: {g2_v:.2f} Kg")
            daily_summary_lines.append(f"• {d:02d}/{month:02d}/{year}: " + " | ".join(parts))

    # Build WhatsApp direct link for sending DTT copy
    wa_url = ""
    if client.phone:
        digits = "".join(c for c in client.phone if c.isdigit())
        if len(digits) >= 8:
            if not digits.startswith("39") and len(digits) <= 10:
                digits = "39" + digits
            days_block = "\n".join(daily_summary_lines) if daily_summary_lines else "Nessuna consegna registrata."
            wa_message = (
                f"*EREDI DI MANZI CATERINA S.N.C.*\n"
                f"*NOTA DI CONSEGNA TENTATA VENDITA (D.P.R. 472/96)*\n"
                f"*Mese:* {month_name} {year} {('N.' + doc_number) if doc_number else ''}\n"
                f"*Cliente:* {client.name}\n"
                f"*Luogo di consegna:* {client.address}\n\n"
                f"*Riepilogo Consegne (Kg):*\n{days_block}\n\n"
                f"*Totale Fior di Latte/Provola:* {tot_g1:.2f} Kg\n"
                f"*Totale Ricotta:* {tot_g2:.2f} Kg"
            )
            wa_url = f"https://wa.me{digits}?text={urllib.parse.quote(wa_message)}"

    return render_template(
        "dtt_print.html",
        client=client,
        month=month,
        month_name=month_name,
        year=year,
        doc_number=doc_number,
        plate=plate,
        rows=rows,
        tot_g1=f"{tot_g1:.2f}".replace(".", ","),
        tot_g2=f"{tot_g2:.2f}".replace(".", ","),
        wa_url=wa_url
    )

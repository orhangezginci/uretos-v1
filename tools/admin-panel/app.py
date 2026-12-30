"""
uretOS admin panel: customers, licences, users and connector boxes. Internal tool for super_admins.

    streamlit run tools/admin-panel/app.py
"""
import secrets
import string
from datetime import datetime, timezone

import streamlit as st

from uretos_client import NotLoggedIn, UretosClient, UretosError

st.set_page_config(page_title="uretOS admin panel", page_icon=":material/admin_panel_settings:")
state = st.session_state
state.setdefault("client", None)  # logged in as soon as it is set
state.setdefault("user", None)
state.setdefault("secret", None)  # a key or start password that is shown only once
state.setdefault("notice", None)


def run(action, *args, notice=None, secret=None, **kwargs):
    """Runs a change and starts the page anew, so that it shows the new state. Errors stay on the page."""
    try:
        result = action(*args, **kwargs)
    except NotLoggedIn:
        raise
    except UretosError as error:
        st.error(str(error))
        return
    if secret:
        state.secret = {**secret, "value": result}
    state.notice = notice
    st.rerun()


def login_page():
    st.title("uretOS admin panel")
    if state.notice:
        st.info(state.notice)
        state.notice = None
    with st.form("login"):
        email = st.text_input("E-mail", key="login_email")
        password = st.text_input("Password", type="password", key="login_password")
        if st.form_submit_button("Log in", type="primary") and email and password:
            client = UretosClient()
            try:
                state.user = client.login(email, password)
            except UretosError as error:
                st.error(str(error))
            else:
                state.client = client
                st.rerun()


def show_secret():
    """Stays on every page until it is confirmed: uretOS cannot show it a second time."""
    with st.container(border=True):
        st.subheader(state.secret["title"])
        st.code(state.secret["value"], language=None)
        st.warning(state.secret["hint"], icon=":material/visibility_off:")
        if st.button("I have saved it", type="primary", key="secret_saved"):
            state.secret = None
            st.rerun()


def choose_customer(client):
    tenant_ids = [tenant["tenant_id"] for tenant in client.tenants()]
    if not tenant_ids:
        st.info("There is no customer yet. Create one under Customers.")
        return None
    return st.selectbox("Customer", tenant_ids, key="customer")


def customers_section(client):
    with st.form("create_customer", clear_on_submit=True):
        st.subheader("New customer")
        tenant_id = st.text_input("Customer ID", key="new_customer", help="Small letters, digits and hyphens, for example acme-gmbh")
        if st.form_submit_button("Create customer") and tenant_id:
            with st.spinner("Creating the customer and its database ..."):
                run(client.create_tenant, tenant_id.strip(), notice=f"Customer {tenant_id} created. Next step: a licence.")
    st.subheader("Customers")
    tenants = client.tenants()
    if tenants:
        st.dataframe([{"Customer": t["tenant_id"], "Status": t["status"], "Created": t["created_at"][:10]} for t in tenants],
                     hide_index=True, alt="Customers")
    else:
        st.caption("No customers yet.")


KEY_HINT = "Send this key to the customer now. uretOS stores only its hash and cannot show it again."


def licences_section(client):
    tenant_id = choose_customer(client)
    if not tenant_id:
        return
    licence = next((entry for entry in client.licences() if entry["tenant_id"] == tenant_id), None)
    secret = {"title": f"Activation key for {tenant_id}", "hint": KEY_HINT}

    if licence is None:
        with st.form("issue_licence"):
            st.subheader("New licence")
            workplaces = st.number_input("Workplaces", 1, 10000, 5, key="new_workplaces", help="On how many PCs uretOS may be activated")
            if st.form_submit_button("Create licence and key", type="primary"):
                run(client.issue_licence, tenant_id, int(workplaces), secret=secret)
        return

    blocked = licence["status"] == "blocked"
    with st.container(horizontal=True):
        st.metric("Workplaces in use", f"{licence['used_workplaces']} of {licence['max_workplaces']}")
        st.metric("Licence", "Blocked" if blocked else "Active")
        st.metric("Key created", licence["key_issued_at"][:10])

    with st.form("change_licence"):
        workplaces = st.number_input("Workplaces", 1, 10000, licence["max_workplaces"], key=f"workplaces_{tenant_id}")
        if st.form_submit_button("Save") and workplaces != licence["max_workplaces"]:
            run(client.update_licence, tenant_id, max_workplaces=int(workplaces), notice="Number of workplaces changed.")

    with st.container(horizontal=True):
        with st.popover("New key", icon=":material/key:"):
            st.markdown("The old key stops working at once. PCs that are already activated keep running.")
            if st.button("Replace key", key="replace_key"):
                run(client.replace_key, tenant_id, secret=secret)
        if blocked:
            if st.button("Unblock licence", icon=":material/lock_open:", key="unblock_licence"):
                run(client.update_licence, tenant_id, status="active", notice="Licence is active again.")
        else:
            with st.popover("Block licence", icon=":material/lock:"):
                st.markdown(f"Nobody at **{tenant_id}** can log in any more. Running sessions end within 15 minutes.")
                if st.button("Block now", key="block_licence"):
                    run(client.update_licence, tenant_id, status="blocked", notice="Licence blocked.")

    st.subheader("Activated PCs")
    if not licence["workplaces"]:
        st.caption("uretOS has not been activated on any PC yet.")
    for place in licence["workplaces"]:
        with st.container(horizontal=True, vertical_alignment="center"):
            st.text(f"{place['name']}, since {place['activated_at'][:10]}")
            with st.popover("Release"):
                st.markdown("This PC is logged out and must be activated again. Its place becomes free.")
                if st.button("Release now", key=f"release_{place['workplace_id']}"):
                    run(client.release_workplace, tenant_id, place["workplace_id"], notice="PC released.")


ROLES = {"admin": "Admin", "user": "User"}


def users_section(client):
    tenant_id = choose_customer(client)
    if not tenant_id:
        return
    users = client.users(tenant_id)

    def password_of(name):
        return {"title": f"Start password for {name}",
                "hint": "Hand it over now, uretOS cannot show it again. It has to be changed at the first login."}

    st.subheader("Users")
    if users:
        st.dataframe([{"Name": u["name"], "E-mail": u["email"], "Role": ROLES[u["role"]], "Status": u["status"],
                       "Start password": "not changed yet" if u["must_change_password"] else ""} for u in users],
                     hide_index=True, alt=f"Users of {tenant_id}")
    else:
        st.caption("No users yet. The first admin can create the own account when activating the first PC, or you create one here.")

    with st.form("create_user"):
        st.subheader("New user")
        name = st.text_input("Name", key="new_name")
        email = st.text_input("E-mail", key="new_email")
        # A customer whose first user is no admin could not manage anything.
        roles = list(ROLES) if users else ["admin"]
        role = st.segmented_control("Role", roles, format_func=ROLES.get, default=roles[-1], key=f"new_role_{len(roles)}")
        if st.form_submit_button("Create user", type="primary"):
            if name and email and role:
                run(client.create_user, tenant_id, email, name, role, secret=password_of(name))
            else:
                st.error("Name, e-mail and role are required.")

    if not users:
        return
    st.subheader("Change a user")
    by_id = {user["user_id"]: user for user in users}
    user = by_id[st.selectbox("User", list(by_id), format_func=lambda u: f"{by_id[u]['name']} ({by_id[u]['email']})", key=f"user_{tenant_id}")]
    user_id, other_role = user["user_id"], "user" if user["role"] == "admin" else "admin"
    with st.container(horizontal=True):
        if st.button(f"Make {ROLES[other_role].lower()}", key="change_role"):
            run(client.update_user, tenant_id, user_id, role=other_role, notice=f"{user['name']} is now {ROLES[other_role].lower()}.")
        if user["status"] == "blocked":
            if st.button("Unblock", key="unblock_user"):
                run(client.update_user, tenant_id, user_id, status="active", notice=f"{user['name']} can log in again.")
        elif st.button("Block", key="block_user"):
            run(client.update_user, tenant_id, user_id, status="blocked", notice=f"{user['name']} is blocked.")
        with st.popover("New start password"):
            st.markdown(f"The password of **{user['name']}** stops working and all logins end.")
            if st.button("Create start password", key="reset_password"):
                run(client.reset_password, tenant_id, user_id, secret=password_of(user["name"]))
        with st.popover("Delete"):
            st.markdown(f"**{user['name']}** can no longer log in. This cannot be undone here.")
            if st.button("Delete user", key="delete_user"):
                run(client.delete_user, tenant_id, user_id, notice=f"{user['name']} deleted.")


def suggest_hardware_id():
    suffix = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(4))
    state.hardware_id = f"{state.customer}-{datetime.now(timezone.utc):%Y%m%d}-{suffix}"


def box_status(box):
    return "Blocked" if box["blocked"] else "Paired" if box["status"] == "paired" else "Waiting for first start"


def change_box(client, boxes, tenant_id):
    st.subheader("Change a connector box")
    box_id = st.selectbox("Connector box", list(boxes), format_func=lambda b: boxes[b]["hardware_id"], key=f"box_{tenant_id}")
    box, name = boxes[box_id], boxes[box_id]["hardware_id"]
    with st.container(horizontal=True):
        with st.popover("Pair again", icon=":material/restart_alt:"):
            st.markdown(f"For a replaced or reset box. The box that uses **{name}** now is no longer accepted. "
                        "The new one pairs itself when it starts. Machines and history stay.")
            with st.form("pair_again"):
                mac_address = st.text_input("MAC address of the box", box["mac_address"], key=f"mac_{box_id}")
                if st.form_submit_button("Allow pairing"):
                    run(client.allow_pairing, box_id, mac_address, notice=f"{name} can pair again.")
        if box["blocked"]:
            if st.button("Unblock box", icon=":material/lock_open:", key="unblock_box"):
                run(client.update_box, box_id, blocked=False, notice=f"{name} is active again.")
        else:
            with st.popover("Block box", icon=":material/lock:"):
                st.markdown(f"uretOS no longer accepts anything from **{name}**.")
                if st.button("Block now", key="block_box"):
                    run(client.update_box, box_id, blocked=True, notice=f"{name} is blocked.")


def boxes_section(client):
    tenant_id = choose_customer(client)
    if tenant_id:
        st.subheader("New connector box")
        with st.container(horizontal=True, vertical_alignment="bottom"):
            hardware_id = st.text_input("Hardware ID", key="hardware_id")
            st.button("Suggest", on_click=suggest_hardware_id)
        mac_address = st.text_input("MAC address", key="mac_address", placeholder="AA:BB:CC:DD:EE:FF")
        if st.button("Create connector box", type="primary") and hardware_id and mac_address:
            run(client.create_box, tenant_id, hardware_id, mac_address,
                notice=f"Box {hardware_id} created. It pairs itself when it starts with this ID.")
    st.subheader("Connector boxes")
    boxes = client.boxes()
    if boxes:
        st.dataframe([{"Hardware ID": b["hardware_id"], "Customer": b["tenant_id"], "MAC address": b["mac_address"],
                       "Status": box_status(b)} for b in boxes], hide_index=True, alt="Connector boxes")
    else:
        st.caption("No connector boxes yet.")
    own = {b["box_id"]: b for b in boxes if b["tenant_id"] == tenant_id}
    if own:
        change_box(client, own, tenant_id)


SECTIONS = {"Customers": customers_section, "Licences": licences_section, "Users": users_section,
            "Connector boxes": boxes_section}


def admin_page(client):
    with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        st.title("uretOS admin panel")
        if st.button(f"Log out {state.user['name']}", icon=":material/logout:", key="logout"):
            try:
                client.logout()
            except UretosError:
                pass  # the cookies are thrown away anyway, and the session runs out by itself
            state.client = state.user = state.secret = None
            st.rerun()
    if state.notice:
        st.success(state.notice)
        state.notice = None
    if state.secret:
        show_secret()
    # Not st.tabs: they would load the data of all sections with every click.
    section = st.segmented_control("Section", list(SECTIONS), default="Customers", key="section",
                                   label_visibility="collapsed", required=True)
    try:
        SECTIONS[section](client)
    except NotLoggedIn:
        state.client = state.user = None
        state.notice = "Your login has ended. Please log in again."
        st.rerun()
    except UretosError as error:
        st.error(str(error))


if state.client is None:
    login_page()
else:
    admin_page(state.client)

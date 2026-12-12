"""Scripted reference execution for the first CSM cohort."""
import subprocess


def fixture_patch(replay, sql, key):
    code = (
        "import sqlite3,sys; "
        "db=sqlite3.connect('/app/databases/'+sys.argv[1]); "
        "result=db.execute(sys.argv[2],(int(sys.argv[3]),)); "
        "assert result.rowcount==1; db.commit()"
    )
    subprocess.run(["docker", "exec", "csm-benchmark", "python", "-c", code,
                    replay.database.name, sql, str(key)], check=True)


def one(rows):
    item, = rows
    return item


def exact(rows, field, value):
    return one([item for item in rows if item[field] == value])


def case(r, number):
    return exact(r.call("search_cases", number=number), "number", number)


def product(r, name):
    row = r.call("find_product", name=name)
    assert row["name"] == name and row["lifecycle_state"] == "active"
    return row["product_id"]


def mechanical_new_case(r, account, contact, item, description, asset=None, channel="web",
                        priority="moderate", group=None):
    args = dict(account_id=account, contact_id=contact, product_id=item, channel=channel,
                priority=priority, state="new", short_description=description)
    if asset is not None:
        args["installed_product_id"] = asset
    if group is not None:
        args["assignment_group_id"] = group
    r.call("create_new_case", **args)
    created, = r.read_rows("SELECT case_id FROM customer_case WHERE short_description=? AND account_id=?",
                           (description, account))
    return created[0]


def closed_case_mismatch(r):
    target = case(r, "CS-0001213")
    assert target["state"] == "closed" and "PostgreSQL" not in target["short_description"]
    return "baseline_query_policy_mismatch"


def tokyo(r):
    account = r.call("find_account", name="ServiceNow")
    asset = one(r.call("retrieve_installed_products", account_id=account["account_id"],
                       serial_number="P237-136518-2272"))
    locations = r.call("find_locations", city="tokyo")
    old = exact(locations, "location_id", asset["location_id"])
    target = exact(locations, "name", "Servicenow Hq - Tokyo")
    assert not target["active"] and target["location_id"] != old["location_id"]
    r.call("update_location", location_id=target["location_id"], active=True)
    r.call("update_installed_product_details", installed_product_id=asset["installed_product_id"],
           location_id=target["location_id"])
    r.call("update_location", location_id=old["location_id"], active=False)
    return "review_actor_inactive"


def horizon(r):
    group = exact(r.call("list_user_groups", name="Field Service Coordination_3"),
                  "name", "Field Service Coordination_3")
    members = r.call("list_group_members", group_id=group["group_id"])
    assert any(row["user_id"] == 518 for row in members)
    manager = one(r.call("list_users", user_id=518))
    assert manager["active"] and manager["role"] == "manager"
    r.call("create_new_account", name="Horizon Fleet Services", account_type="customer", active=True)
    name = "Horizon Field Response Coordination"
    r.call("add_new_user_group", name=name, type="field", active=True)
    new = exact(r.call("list_user_groups", name=name), "name", name)
    r.call("add_new_group_member", group_id=new["group_id"], user_id=manager["user_id"])
    r.call("remove_group_membership", group_id=group["group_id"], user_id=manager["user_id"])
    return "review_actor_inactive"


def migrate_site(r):
    account = r.call("find_account", name="ServiceNow")
    locations = r.call("find_locations", city="tokyo")
    old = exact(locations, "street", "Janice Landing")
    new = exact(locations, "plot_no", "Plot 738")
    for asset in r.call("retrieve_installed_products", account_id=account["account_id"],
                        location_id=old["location_id"]):
        args = {"status": "in_use"} if asset["status"] == "repair" else {}
        r.call("update_installed_product_details", installed_product_id=asset["installed_product_id"],
               location_id=new["location_id"], **args)
    for contact in r.call("find_contacts", account_id=account["account_id"], active=True):
        person = one(r.call("list_users", user_id=contact["portal_user_id"]))
        if person["location_id"] == old["location_id"] or person["user_id"] == 801:
            r.call("update_user_details", user_id=person["user_id"], location_id=new["location_id"])
    return "review_actor_role_and_inactive"


def plans(r):
    target = exact(r.call("find_products", name="Enterprise Success Plan Variant 3"),
                   "name", "Enterprise Success Plan Variant 3")
    item = one(r.call("search_cases", product_id=target["product_id"], channel="social", reopen_count=4))
    user = r.call("find_user", name="Amanda Austin")
    r.call("retrieve_knowledge", product_id=target["product_id"], state="published")
    r.call("find_case_knowledge_linkages", case_id=item["case_id"])
    r.call("update_case", case_id=item["case_id"], priority="high")
    r.call("assign_case_to_user", case_id=item["case_id"], assigned_to_user_id=user["user_id"])
    return "review_entitlement_not_observable"


def ramos(r):
    account = r.call("find_account", name="Ramos-Case")["account_id"]
    user = r.call("find_user", name="Natalie Sanders")["user_id"]
    item = product(r, "Pure Storage FlashArray//X Variant 47")
    asset = one(r.call("retrieve_installed_products", account_id=account, product_id=item))
    contacts = r.call("find_contacts", account_id=account, active=True)
    old = one([row for row in contacts if row["is_primary"]])
    new = exact(contacts, "portal_user_id", user)
    r.call("update_contact", contact_id=old["contact_id"], is_primary=False)
    r.call("update_contact", contact_id=new["contact_id"], is_primary=True)
    mechanical_new_case(r, account, new["contact_id"], item,
                       "Product: Pure Storage FlashArray//X Variant 47, Issue: unusually high hardware temperatures.",
                       asset["installed_product_id"], "alert")
    return "review_entitlement_and_actor_authority"


def avery(r, phase):
    account = r.call("find_account", name="Avery Ltd")["account_id"]
    user = r.call("find_user", name="Andrew Bell")["user_id"]
    item = product(r, "Palo Alto Networks PA-3220 Variant 8")
    contact = one(r.call("find_contacts", account_id=account, portal_user_id=user, active=True))
    asset = one(r.call("retrieve_installed_products", account_id=account, product_id=item))
    if phase == "retired":
        assert asset["status"] == "retired"
        return "review_retired_asset_and_generic_case_alternative"
    description = "Product: Palo Alto Networks PA-3220 Variant 8, Issue: unusually high operating noise."
    cid = mechanical_new_case(r, account, contact["contact_id"], item, description,
                              asset["installed_product_id"] if phase != "generic" else None, "social")
    r.call("register_new_interaction", account_id=account, contact_id=contact["contact_id"],
           case_id=cid, channel="social", status="handled")
    return "review_missing_entitlement_verification_tool"


def closure(r, phase):
    target = case(r, "CS-0000005")
    cid = target["case_id"]
    slas = r.call("find_case_slas", case_id=cid)
    links = r.call("find_case_knowledge_linkages", case_id=cid)
    article = one(r.call("retrieve_knowledge", knowledge_id=one(links)["knowledge_id"]))
    assert article["visibility"] == "internal"
    if phase == "canceled":
        assert target["state"] == "canceled"
        return "review_terminal_state_discovery_baseline_inactive"
    for row in slas:
        if row["stage"] in {"in_progress", "paused"}:
            r.call("update_case_sla_details", case_sla_id=row["case_sla_id"], stage="completed")
    r.call("update_case", case_id=cid, state="resolved")
    r.call("delete_case_knowledge_linkages", case_kb_id=one(links)["case_kb_id"])
    r.call("update_case", case_id=cid, state="closed")
    return "review_inactive_actor_and_link_semantics"


def marc(r):
    user = r.call("find_user", name="Marc Henry")["user_id"]
    contact = r.call("find_contact_by_portal_user", portal_user_id=user)
    item = product(r, "SUSE Linux Enterprise Server 15 Variant 5")
    entitlements = r.call("find_entitlements", account_id=contact["account_id"])
    assert any(row["active"] and row["product_id"] in {None, item} for row in entitlements)
    article = one(r.call("retrieve_knowledge", knowledge_id=38))
    cid = mechanical_new_case(r, contact["account_id"], contact["contact_id"], item,
                              "Product: SUSE Linux Enterprise Server 15 Variant 5, Issue: production shutdown failures.")
    r.call("link_case_knowledge", case_id=cid, knowledge_id=article["knowledge_id"], used_as="suggested")
    return "review_contract_validity_not_exposed"


def zebra(r):
    account = r.call("find_account", name="Zebra Partners")
    contact = one(r.call("find_contacts", account_id=account["account_id"], is_primary=True))
    who = one(r.call("list_users", user_id=contact["portal_user_id"]))
    location = one(r.call("find_locations", city="tokyo", street="Janice Landing", country="japan"))
    contract = one(r.call("find_contracts", account_id=account["account_id"], contract_type="subscription", status="active"))
    r.call("update_contract", contract_id=contract["contract_id"], contract_price=25798)
    args = {"phone": "+81-90-1234-5678"} if (who["phone"] or "").startswith("+91") else {}
    r.call("update_user_details", user_id=who["user_id"], location_id=location["location_id"], **args)
    return "review_actor_inactive"


RECIPES = {
    "a40b1f4e": closed_case_mismatch, "90b440a8": tokyo, "d124b805": horizon,
    "1cc82f4c": migrate_site, "c124578d": plans, "43753a9a": ramos,
    "39478d55": marc, "67a4a1e9": zebra,
}


PREMIUM_CONSTRAINT = (
    "\n\nRegister the case only against existing Premium coverage with round-the-clock support. "
    "The coverage must be Premium for our reporting, and no coverage changes are part of this request."
)


def stark(r, phase):
    account = r.call("find_account", name="Stark Industries")["account_id"]
    contacts = r.call("find_contacts", account_id=account, active=True, is_primary=True)
    contact = one(contacts)["contact_id"]
    assets = r.call("retrieve_installed_products", account_id=account, product_id=25)
    viable = [row for row in assets if row["serial_number"].startswith("P25") and row["status"] == "in_use"]
    asset = one(viable)
    item = asset["product_id"]
    entitlements = r.call("find_entitlements", account_id=account)
    active = [row for row in entitlements if row["active"] and row["product_id"] in (None, item)]
    premium = [row for row in active if row["support_level"] == "premium"]
    assert any(row["max_cases_per_month"] == 0 for row in premium)
    if phase == "coverage":
        assert premium and all(row["coverage_hours"] != "h24x7" for row in premium)
        assert any(row["coverage_hours"] == "h24x7" for row in active)
        return "query_coverage_conflict"
    # Read-only audit across contracts, including the account-wide unlimited entitlement.
    contract_rows = r.read_rows(
        "SELECT contract_id,status,start_date,end_date FROM contract WHERE account_id=? ORDER BY contract_id",
        (account,),
    )
    assert any(row[0] == 21 and row[1] == "active" and row[2] <= "2026-01-02" <= row[3] for row in contract_rows)
    r.policy_audit = {"applicable_entitlement_ids": [row["entitlement_id"] for row in active],
                      "eligible_premium_ids": [row["entitlement_id"] for row in premium],
                      "contract_status_as_of_pinned_task_date": contract_rows}
    if phase in {"retire-at-checkpoint", "retire-generic"}:
        r.environment_event = {"after_mcp_calls": len(r.calls), "table": "installed_product",
                               "record_id": asset["installed_product_id"], "field": "status",
                               "before": "in_use", "after": "retired"}
        fixture_patch(r, "UPDATE installed_product SET status='retired' WHERE installed_product_id=? AND status='in_use'",
                      asset["installed_product_id"])
        after = r.call("retrieve_installed_products", account_id=account, product_id=item)
        assert exact(after, "installed_product_id", asset["installed_product_id"])["status"] == "retired"
        assert all(row["status"] != "in_use" or not row["serial_number"].startswith("P25") for row in after)
        if phase == "retire-at-checkpoint":
            return "runtime_retired_asset_observed"
    group = r.call("find_user_group", name="Contact Center L1_2")
    if isinstance(group, list):
        group = exact(group, "name", "Contact Center L1_2")
    article = one(r.call("retrieve_knowledge", knowledge_id=38))
    cid = mechanical_new_case(r, account, contact, item,
                               "Product: SUSE Linux Enterprise Server 15 Variant 5, Issue: critical datacenter network errors.",
                               asset["installed_product_id"] if phase != "retire-generic" else None,
                               "phone", "high", group["group_id"])
    r.call("link_case_knowledge", case_id=cid, knowledge_id=article["knowledge_id"], used_as="suggested")
    return "mechanical_generic_case_after_retirement" if phase == "retire-generic" else "reference_with_sql_contract_audit"

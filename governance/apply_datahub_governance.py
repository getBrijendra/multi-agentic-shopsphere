"""Apply governance metadata to DataHub: domains, owners (teams), glossary, descriptions,
and PII / Confidential tags on datasets and columns.

This metadata is the "context graph" the agents read, and the tags drive the OPA policies.
Run with the main venv (it has acryl-datahub):
    ..\\.venv\\Scripts\\python governance\\apply_datahub_governance.py
"""
import os
import time

from datahub.emitter.mce_builder import (make_dataset_urn_with_platform_instance, make_domain_urn,
                                         make_term_urn, make_group_urn, make_tag_urn)
from datahub.emitter.mcp import MetadataChangeProposalWrapper
from datahub.emitter.rest_emitter import DatahubRestEmitter
from datahub.metadata.schema_classes import (
    AuditStampClass, CorpGroupInfoClass, DomainPropertiesClass, DomainsClass,
    EditableDatasetPropertiesClass, EditableSchemaFieldInfoClass, EditableSchemaMetadataClass,
    GlobalTagsClass, GlossaryNodeInfoClass, GlossaryTermAssociationClass, GlossaryTermInfoClass,
    GlossaryTermsClass, OwnerClass, OwnershipClass, OwnershipTypeClass, TagAssociationClass,
    TagPropertiesClass)

GMS = os.getenv("DATAHUB_GMS_URL", "http://localhost:8080")
TOKEN = os.getenv("DATAHUB_TOKEN")
ENV = "DEV"
NOW = AuditStampClass(time=int(time.time() * 1000), actor="urn:li:corpuser:datahub")

DOMAINS = {
    "operations": ("Operations", "ERP: products, inventory, orders, fulfilment."),
    "customer":   ("Customer", "CRM: customer master data, loyalty, support, marketing."),
    "digital":    ("Digital", "Web/app engagement: reviews, clickstream, carts."),
    "finance":    ("Finance", "Payments and financial reporting in the data lake."),
}
TEAMS = {
    "erp-team": ("ERP Team", "operations"), "crm-team": ("CRM Team", "customer"),
    "digital-team": ("Digital Team", "digital"), "finance-team": ("Finance Team", "finance"),
}
TAGS = {
    "PII": ("Personally identifiable information. Masked unless the user has PII clearance.", "#d9534f"),
    "Confidential": ("Commercially sensitive. Requires Confidential clearance.", "#f0ad4e"),
}
GLOSSARY = {
    "Customer": "A person with a CRM record (crm.customers). customer_id is the enterprise-wide customer key.",
    "Order": "A sales order in the ERP (erp orders). order_number (SO-YYYY-NNNNNN) links orders to payments, shipments, invoices and support tickets.",
    "GMV": "Gross Merchandise Value: sum of order total_amount (incl. GST) for non-cancelled orders.",
    "Net Revenue": "Captured payment amount_inr minus refunds; source of truth is the payments dataset in the data lake.",
    "Gross Margin": "Revenue minus cost of goods (unit_cost x quantity). Confidential.",
    "Loyalty Tier": "Bronze < Silver < Gold < Platinum, based on lifetime loyalty points.",
    "CSAT": "Customer satisfaction score 1-5 captured when a support ticket is resolved.",
    "Abandoned Cart": "A cart with status 'abandoned': items added but no order placed.",
}

# dataset key -> (platform, platform_instance, name, domain, owner team, description,
#                 dataset tags, dataset glossary terms, {column: (description, [tags], [terms])})
DATASETS = {
    # ---------------- ERP (SQLite) ----------------
    "erp.categories": ("sqlite", "erp", "main.categories", "operations", "erp-team",
        "Product category master (15 categories grouped into Electronics, Fashion, Home, Beauty, Media, Kids, Sports).",
        [], [], {}),
    "erp.suppliers": ("sqlite", "erp", "main.suppliers", "operations", "erp-team",
        "Supplier master with contact details, GSTIN and supplier rating (1-5).", [], [],
        {"contact_email": ("Supplier contact email.", ["PII"], []),
         "gstin": ("Supplier GST identification number.", ["Confidential"], [])}),
    "erp.warehouses": ("sqlite", "erp", "main.warehouses", "operations", "erp-team",
        "Fulfilment warehouses (Bengaluru, Mumbai, Delhi, Hyderabad, Kolkata).", [], [], {}),
    "erp.products": ("sqlite", "erp", "main.products", "operations", "erp-team",
        "Product catalogue. sku/product_id is the enterprise product key used by reviews (Mongo), carts and daily sales. "
        "Joins: category_id -> categories, supplier_id -> suppliers.", [], [],
        {"unit_cost": ("Purchase cost per unit in INR.", ["Confidential"], ["Gross Margin"]),
         "list_price": ("Selling price per unit in INR (excl. GST).", [], [])}),
    "erp.inventory": ("sqlite", "erp", "main.inventory", "operations", "erp-team",
        "Stock on hand per product per warehouse; reorder when qty_on_hand < reorder_level.", [], [], {}),
    "erp.orders": ("sqlite", "erp", "main.orders", "operations", "erp-team",
        "Sales order header, Jan-Sep 2026. customer_id -> CRM crm.customers.customer_id; order_number links to "
        "S3 payments/shipments/invoices and CRM support_tickets. status: delivered, shipped, processing, cancelled, returned. "
        "channel: web, mobile_app, store, marketplace. Amounts in INR; total_amount = subtotal - discount + tax (18% GST).",
        [], ["Order", "GMV"],
        {"customer_id": ("Customer key; lives in CRM (Postgres crm.customers).", [], ["Customer"]),
         "total_amount": ("Order total in INR incl. GST.", [], ["GMV"])}),
    "erp.order_items": ("sqlite", "erp", "main.order_items", "operations", "erp-team",
        "Order lines. order_id -> orders.order_id, product_id -> products.product_id. line_total = unit_price x quantity (INR).",
        [], ["Order"], {}),

    # ---------------- CRM (Postgres) ----------------
    "crm.customers": ("postgres", None, "crm.crm.customers", "customer", "crm-team",
        "Customer master (golden record). customer_id is referenced by ERP orders, S3 payments and Mongo reviews/sessions/carts. "
        "segment: new, regular, vip, at_risk, churned.", [], ["Customer"],
        {"first_name": ("Customer first name.", ["PII"], []), "last_name": ("Customer last name.", ["PII"], []),
         "email": ("Customer email address.", ["PII"], []), "phone": ("Customer phone number.", ["PII"], []),
         "date_of_birth": ("Customer date of birth.", ["PII"], [])}),
    "crm.addresses": ("postgres", None, "crm.crm.addresses", "customer", "crm-team",
        "Customer shipping/billing addresses. customer_id -> customers.", [], [],
        {"line1": ("Street address.", ["PII"], []), "postcode": ("PIN code.", ["PII"], [])}),
    "crm.loyalty_accounts": ("postgres", None, "crm.crm.loyalty_accounts", "customer", "crm-team",
        "Loyalty programme membership, one per customer.", [], ["Loyalty Tier"],
        {"tier": ("Bronze, Silver, Gold or Platinum.", [], ["Loyalty Tier"])}),
    "crm.support_tickets": ("postgres", None, "crm.crm.support_tickets", "customer", "crm-team",
        "Customer support tickets. order_number -> ERP orders.order_number. status: open, in_progress, resolved, closed.",
        [], ["CSAT"], {"csat_score": ("CSAT 1-5, set when resolved.", [], ["CSAT"])}),
    "crm.marketing_campaigns": ("postgres", None, "crm.crm.marketing_campaigns", "customer", "crm-team",
        "Marketing campaigns in 2026 with channel and budget.", [], [],
        {"budget_inr": ("Campaign budget in INR.", ["Confidential"], [])}),
    "crm.campaign_responses": ("postgres", None, "crm.crm.campaign_responses", "customer", "crm-team",
        "Customer responses per campaign: sent, opened, clicked, converted, unsubscribed.", [], [], {}),

    # ---------------- Digital (MongoDB) ----------------
    "digital.product_reviews": ("mongodb", None, "digital.product_reviews", "digital", "digital-team",
        "Verified product reviews (rating 1-5) with nested product {product_id, sku, name}. customer_id -> CRM; "
        "order_number -> ERP.", [], [], {}),
    "digital.clickstream_sessions": ("mongodb", None, "digital.clickstream_sessions", "digital", "digital-team",
        "Web/app sessions Jul-Sep 2026 with an embedded events array (page_view, add_to_cart). customer_id null = anonymous.",
        [], [], {}),
    "digital.carts": ("mongodb", None, "digital.carts", "digital", "digital-team",
        "Shopping carts (status abandoned/active) with item lines and cart_value in INR.", [], ["Abandoned Cart"], {}),

    # ---------------- Data lake (S3) ----------------
    "lake.payments": ("s3", "datalake", "shopsphere-datalake/raw/payments", "finance", "finance-team",
        "Payment gateway export (CSV, partitioned year/month). order_number -> ERP orders; customer_id -> CRM. "
        "status: captured, refunded, failed. Source of truth for Net Revenue.", ["Confidential"], ["Net Revenue"],
        {"gateway_fee_inr": ("Gateway fee charged (INR).", ["Confidential"], [])}),
    "lake.shipments": ("s3", "datalake", "shopsphere-datalake/raw/shipments", "operations", "erp-team",
        "Logistics partner feed (JSON Lines). order_number -> ERP orders. status: in_transit, delivered, rto_delivered.",
        [], [], {}),
    "lake.daily_sales": ("s3", "datalake", "shopsphere-datalake/curated/daily_sales", "finance", "finance-team",
        "Curated daily sales by category (Parquet), derived from ERP orders + order_items + products. "
        "Excludes cancelled orders.", ["Confidential"], ["GMV", "Gross Margin"],
        {"cost_inr": ("Cost of goods sold (INR).", ["Confidential"], ["Gross Margin"]),
         "gross_margin_inr": ("revenue_inr - cost_inr.", ["Confidential"], ["Gross Margin"])}),
}


def tags(names):
    return GlobalTagsClass(tags=[TagAssociationClass(tag=make_tag_urn(n)) for n in names])


def terms(names):
    return GlossaryTermsClass(terms=[GlossaryTermAssociationClass(urn=make_term_urn(n)) for n in names],
                              auditStamp=NOW)


def main():
    emitter = DatahubRestEmitter(GMS, token=TOKEN)
    emitter.test_connection()
    mcps = []

    for key, (name, desc) in DOMAINS.items():
        mcps.append(MetadataChangeProposalWrapper(entityUrn=make_domain_urn(key),
                                                  aspect=DomainPropertiesClass(name=name, description=desc)))
    for key, (name, dom) in TEAMS.items():
        mcps.append(MetadataChangeProposalWrapper(entityUrn=make_group_urn(key), aspect=CorpGroupInfoClass(
            displayName=name, description=f"Owns the {DOMAINS[dom][0]} domain data.", admins=[], members=[], groups=[])))
    for name, (desc, color) in TAGS.items():
        mcps.append(MetadataChangeProposalWrapper(entityUrn=make_tag_urn(name),
                                                  aspect=TagPropertiesClass(name=name, description=desc, colorHex=color)))
    node = "urn:li:glossaryNode:shopsphere"
    mcps.append(MetadataChangeProposalWrapper(entityUrn=node, aspect=GlossaryNodeInfoClass(
        name="ShopSphere Business Glossary", definition="Business terms used across ShopSphere data.")))
    for term, definition in GLOSSARY.items():
        mcps.append(MetadataChangeProposalWrapper(entityUrn=make_term_urn(term), aspect=GlossaryTermInfoClass(
            name=term, definition=definition, termSource="INTERNAL", parentNode=node)))

    for key, (platform, inst, name, dom, team, desc, ds_tags, ds_terms, cols) in DATASETS.items():
        urn = make_dataset_urn_with_platform_instance(platform, name, inst, ENV)
        mcps += [
            MetadataChangeProposalWrapper(entityUrn=urn, aspect=DomainsClass(domains=[make_domain_urn(dom)])),
            MetadataChangeProposalWrapper(entityUrn=urn, aspect=EditableDatasetPropertiesClass(description=desc)),
            MetadataChangeProposalWrapper(entityUrn=urn, aspect=OwnershipClass(
                owners=[OwnerClass(owner=make_group_urn(team), type=OwnershipTypeClass.TECHNICAL_OWNER)])),
            MetadataChangeProposalWrapper(entityUrn=urn, aspect=tags(ds_tags)),
            MetadataChangeProposalWrapper(entityUrn=urn, aspect=terms(ds_terms)),
        ]
        if cols:
            mcps.append(MetadataChangeProposalWrapper(entityUrn=urn, aspect=EditableSchemaMetadataClass(
                editableSchemaFieldInfo=[
                    EditableSchemaFieldInfoClass(fieldPath=col, description=cdesc,
                                                 globalTags=tags(ctags) if ctags else None,
                                                 glossaryTerms=terms(cterms) if cterms else None)
                    for col, (cdesc, ctags, cterms) in cols.items()])))

    for mcp in mcps:
        emitter.emit(mcp)
    print(f"Emitted {len(mcps)} aspects: {len(DOMAINS)} domains, {len(TEAMS)} teams, {len(TAGS)} tags, "
          f"{len(GLOSSARY)} glossary terms, {len(DATASETS)} datasets governed.")


if __name__ == "__main__":
    main()

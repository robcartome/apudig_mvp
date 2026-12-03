from html.parser import HTMLParser
from pathlib import Path
import re
from types import SimpleNamespace

from django.conf import settings
from django.template import Context, Template
from django.template.loader import get_template
from django.test import SimpleTestCase


class ActionParser(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.slot = None
        self.actions = {"quick": [], "secondary": []}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if "table-actions__quick" in classes:
            self.slot = "quick"
        if "table-actions__menu" in classes:
            self.slot = "secondary"
        if "table-action" in classes:
            self.actions[self.slot].append(attrs)


RECORD_PK = "12345678-1234-1234-1234-123456789abc"


class TableActionsTest(SimpleTestCase):
    def render_actions(self, path, **context):
        source = (Path(settings.BASE_DIR) / "templates" / path).read_text(encoding="utf-8")
        start = source.index("{% table_actions %}")
        end = source.index("{% endtable_actions %}", start) + len("{% endtable_actions %}")
        return Template("{% load table_actions l10n %}" + source[start:end]).render(
            Context({"csrf_token": "test-token", **context})
        )

    def test_empty_conditional_actions_omit_menu(self):
        template = Template(
            '{% load table_actions %}{% table_actions %}<a>Ver</a>'
            '{% secondary_actions %}{% if allowed %}<button>Eliminar</button>'
            '{% endif %}{% endtable_actions %}'
        )
        html = template.render(Context({"allowed": False}))
        self.assertIn("<a>Ver</a>", html)
        self.assertNotIn("data-table-actions-toggle", html)
        self.assertNotIn("Eliminar", html)

    def test_slots_keep_html_and_escape_untrusted_values(self):
        template = Template(
            '{% load table_actions %}{% table_actions %}<a title="{{ name }}">Ver</a>'
            '{% secondary_actions %}<form method="post">{% csrf_token %}'
            '<button name="action" value="delete">Eliminar</button></form>'
            '{% endtable_actions %}'
        )
        html = template.render(Context({"name": '<script>"', "csrf_token": "test-token"}))
        self.assertIn('&lt;script&gt;&quot;', html)
        self.assertIn('name="csrfmiddlewaretoken" value="test-token"', html)
        self.assertIn('name="action" value="delete"', html)
        self.assertIn("data-table-actions-toggle", html)

    def test_no_actions_render_no_controls(self):
        template = Template('{% load table_actions %}{% table_actions %}{% endtable_actions %}')
        self.assertEqual(template.render(Context()).strip(), "")

    def test_sales_draft_quick_actions_and_post_forms(self):
        html = self.render_actions(
            "sales/document_list.html",
            v=SimpleNamespace(pk=RECORD_PK, status="DRAFT", pos_transaction=None),
            can_manage_sales_documents=True, can_authorize_sales_documents=True,
        )
        quick = ActionParser(html).actions["quick"]
        self.assertEqual([item["title"] for item in quick], ["Detalle del documento"])
        secondary = ActionParser(html).actions["secondary"]
        self.assertIn("Editar documento", [item["title"] for item in secondary])
        self.assertEqual(html.count("ti-file-type-pdf"), 1)
        self.assertIn('onsubmit="return confirm(', html)
        self.assertEqual(html.count('name="csrfmiddlewaretoken"'), 3)

    def test_sales_closed_and_readonly_rows_keep_pdf_in_menu(self):
        for status, manager in [("ISSUED", True), ("CANCELLED", False), ("DRAFT", False)]:
            with self.subTest(status=status, manager=manager):
                html = self.render_actions(
                    "sales/document_list.html",
                    v=SimpleNamespace(pk=RECORD_PK, status=status, pos_transaction=None),
                    can_manage_sales_documents=manager,
                )
                quick = ActionParser(html).actions["quick"]
                self.assertEqual([item["title"] for item in quick], ["Detalle del documento"])
                secondary = ActionParser(html).actions["secondary"]
                self.assertIn("Ver PDF / imprimir", [item["title"] for item in secondary])
                self.assertEqual(html.count("ti-file-type-pdf"), 1)
                self.assertNotIn("Editar documento", html)
                self.assertIn("data-table-actions-toggle", html)

    def test_sales_pos_draft_preserves_editor_and_hides_issue_delete(self):
        html = self.render_actions(
            "sales/document_list.html",
            v=SimpleNamespace(pk=RECORD_PK, status="DRAFT", pos_transaction=SimpleNamespace(pk=RECORD_PK)),
            can_manage_sales_documents=True, can_authorize_sales_documents=True,
        )
        self.assertIn(f"?draft={RECORD_PK}", html)
        self.assertNotIn("Aprobar y emitir", html)
        self.assertNotIn("Eliminar borrador", html)

    def test_purchases_keep_state_permissions_and_payment_hook(self):
        for status in ("DRAFT", "REGISTERED", "CANCELLED"):
            with self.subTest(status=status):
                html = self.render_actions(
                    "purchases/document_list.html",
                    doc=SimpleNamespace(pk=RECORD_PK, document_status=status, payment_status="PENDING"),
                    can_manage_purchase_documents=True, can_authorize_purchase_documents=True,
                )
                self.assertEqual(len(ActionParser(html).actions["quick"]), 1)
                self.assertEqual('js-quick-payment' in html, status == "REGISTERED")
                self.assertEqual('Eliminar borrador' in html, status == "DRAFT")
                if status == "REGISTERED":
                    self.assertIn('class="table-action table-action--danger" title="Anular compra"', html)
        html = self.render_actions(
            "purchases/document_list.html",
            doc=SimpleNamespace(pk=RECORD_PK, document_status="REGISTERED", payment_status="PENDING"),
        )
        self.assertNotIn("data-table-actions-toggle", html)
        self.assertNotIn("js-quick-payment", html)

    def test_locked_movements_keep_preview_without_edit_delete(self):
        html = self.render_actions(
            "inventory/movement_list.html",
            obj=SimpleNamespace(pk=RECORD_PK, status="CONFIRMED", is_locked_for_changes=True),
        )
        self.assertEqual(len(ActionParser(html).actions["quick"]), 1)
        self.assertIn(f'data-bs-target="#movementModal-{RECORD_PK}"', html)
        self.assertNotIn('title="Editar"', html)
        self.assertNotIn('title="Eliminar"', html)

    def test_every_project_template_compiles(self):
        for path in (Path(settings.BASE_DIR) / "templates").rglob("*.html"):
            name = path.relative_to(Path(settings.BASE_DIR) / "templates").as_posix()
            with self.subTest(template=name):
                get_template(name)

    def test_tables_without_details_keep_all_actions_in_menu(self):
        html = self.render_actions(
            "partners/supplier_list.html", obj=SimpleNamespace(pk=RECORD_PK),
        )
        actions = ActionParser(html).actions
        self.assertEqual(actions["quick"], [])
        self.assertEqual([item["title"] for item in actions["secondary"]], ["Editar", "Eliminar"])
        self.assertIn("data-table-actions-toggle", html)

    def test_product_details_and_edit_are_quick_actions(self):
        html = self.render_actions(
            "inventory/product_list.html", obj=SimpleNamespace(pk=RECORD_PK, name="Producto"),
            can_view_product_details=True,
        )
        actions = ActionParser(html).actions
        self.assertEqual([item["title"] for item in actions["quick"]], ["Ver detalles", "Editar"])
        self.assertEqual([item["title"] for item in actions["secondary"]], ["Eliminar"])

    def test_all_templates_reserve_quick_slot_for_details_icons(self):
        for path in (Path(settings.BASE_DIR) / "templates").rglob("*.html"):
            source = path.read_text(encoding="utf-8")
            for block in re.findall(r'{% table_actions %}(.*?){% secondary_actions %}', source, re.S):
                actions = re.findall(r'<a\b.*?</a\s*>|<button\b.*?</button>', block, re.S)
                with self.subTest(template=path.name):
                    self.assertLessEqual(len(actions), 2 if path.name == "product_list.html" else 1)
                    for action in actions:
                        self.assertRegex(action, r'\bti-(eye|edit)\b' if path.name == 'product_list.html' else r'\bti-eye\b')

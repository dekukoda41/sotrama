import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate, today

RISK_OPPORTUNITY_STATUS_TRANSITIONS = {
    "Draft": {"Under Review"},
    "Under Review": {"Approved", "Draft"},
    "Approved": {"In Progress", "Under Review"},
    "In Progress": {"Closed", "Approved"},
    "Closed": set(),
}


class RiskOpportunity(Document):
    """
    ISO 9001:2015 Risk & Opportunity Register — Clause 6.1
    Manages risks and opportunities per E.MNG.11 with workflow-driven lifecycle.
    """

    def validate(self):
        self._validate_dates()
        self._set_company()
        self._validate_company_access()
        self._validate_responsible()
        self._validate_status_transition()
        self._validate_system_managed_fields()

    def _validate_dates(self):
        """Validate date fields."""
        if self.deadline and getdate(self.deadline) < getdate(today()):
            # Warn but don't block — overdue risks still need to be recorded
            frappe.msgprint(
                _("Deadline is in the past. Please review urgency."),
                alert=True,
                indicator="orange"
            )

    def _set_company(self):
        """Set company from TP Settings or user default if not set."""
        if not self.company:
            from sotrama.tp.settings import get_tp_setting
            self.company = get_tp_setting("default_company") or frappe.defaults.get_user_default("Company")

    def _validate_company_access(self):
        """Ensure user has access to the document's company."""
        if self.company:
            from sotrama.tp.settings import validate_company_access
            validate_company_access(self.company, "Risk Opportunity")

    def _validate_responsible(self):
        """Validate responsible role is from allowed options."""
        # Derive allowed roles from DocType field options to avoid duplication
        meta = frappe.get_meta(self.doctype)
        field = meta.get_field("responsible")
        allowed_roles = [opt for opt in (field.options or "").split("\n") if opt] if field else []
        if self.responsible and self.responsible not in allowed_roles:
            frappe.throw(_("Invalid responsible role: {0}").format(self.responsible))

    def _validate_status_transition(self):
        """Enforce server-side status transitions per RISK_OPPORTUNITY_STATUS_TRANSITIONS."""
        previous = self.get_doc_before_save()
        if self.docstatus == 0 and self.status != "Draft":
            frappe.throw(_("A new Risk Opportunity must start in Draft status."))
        if not previous or previous.docstatus != 1 or previous.status == self.status:
            return
        if self.status not in RISK_OPPORTUNITY_STATUS_TRANSITIONS.get(previous.status, set()):
            frappe.throw(
                _("Status cannot change from {0} to {1}.").format(
                    previous.status, self.status
                )
            )

    def _validate_system_managed_fields(self):
        """Protect fields managed by workflow."""
        system_fields = ("status",)
        previous = self.get_doc_before_save()
        if not previous:
            if any(self.get(fieldname) for fieldname in system_fields if self.get(fieldname) != "Draft"):
                frappe.throw(_("Status is managed by the workflow."))
            return

        for fieldname in system_fields:
            current_value = self.get(fieldname)
            previous_value = previous.get(fieldname)
            if current_value != previous_value:
                frappe.throw(
                    _("{0} is managed by the workflow.").format(
                        frappe.get_meta(self.doctype).get_label(fieldname)
                    )
                )

    def submit(self):
        """Apply the 'Submit' workflow transition (Draft → Under Review).

        Overrides Document.submit so the workflow state machine drives the
        status change instead of bypassing it.
        """
        if self.status == "Draft":
            self._apply_workflow_transition("Under Review", "Submit")
        else:
            super().submit()

    @frappe.whitelist()
    def approve(self):
        """Workflow action: Approve (Under Review → Approved)."""
        self._apply_workflow_transition("Approved", "Approve")

    @frappe.whitelist()
    def start_action(self):
        """Workflow action: Start Action (Approved → In Progress)."""
        self._apply_workflow_transition("In Progress", "Start Action")

    @frappe.whitelist()
    def close(self):
        """Workflow action: Close (In Progress → Closed)."""
        self._apply_workflow_transition("Closed", "Close")

    def _apply_workflow_transition(self, next_state: str, action: str | None = None):
        """Apply a workflow transition with role-based permission checking.

        Uses ``db_set`` to bypass ``validate()`` so that
        ``_validate_system_managed_fields`` does not block workflow-driven
        status changes.
        """
        workflow_name = f"{self.doctype} Workflow"
        if not frappe.db.exists("Workflow", workflow_name):
            frappe.throw(
                _("No workflow found for {0}").format(self.doctype),
                frappe.PermissionError,
            )

        workflow = frappe.get_doc("Workflow", workflow_name)
        current_state = self.status

        # Find matching transitions from current state to next_state
        matching = [
            t
            for t in (workflow.transitions or [])
            if t.next_state == next_state
        ]
        if not matching:
            frappe.throw(
                _("No valid transition from {0} to {1}").format(
                    current_state, next_state
                ),
                frappe.PermissionError,
            )

        # Check that the current user has one of the allowed roles
        user_roles = set(frappe.get_roles(frappe.session.user))
        if not any(t.allowed in user_roles for t in matching):
            frappe.throw(
                _("Not permitted to perform action {0}").format(
                    action or next_state
                ),
                frappe.PermissionError,
            )

        # Resolve the target state's doc_status
        target_doc_status = "0"
        for s in (workflow.states or []):
            if s.state == next_state:
                target_doc_status = s.doc_status or "0"
                break

        # Apply the transition via db_set to avoid validate() blocking
        self.db_set("status", next_state)
        if target_doc_status == "1":
            self.db_set("docstatus", 1)

        self.add_comment(
            "Edit",
            _("Workflow: {0} → {1}").format(current_state, next_state),
        )

    def on_submit(self):
        """Hook for future notifications or integrations."""

    def on_cancel(self):
        """Hook for future cleanup on cancellation."""
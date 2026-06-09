from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class ResUsers(models.Model):
    _inherit = "res.users"

    hospital_organization_id = fields.Many2one(
        "hospital.organization",
        string="المستشفى التابع له",
        compute="_compute_hospital_organization_id",
        store=False,
        help="يستخدم لعزل بيانات كل مستشفى عن المستشفيات الأخرى.",
    )

    def _compute_hospital_organization_id(self):
        self.env.cr.execute("SELECT to_regclass('public.hospital_user_profile')")
        if not self.env.cr.fetchone()[0]:
            for user in self:
                user.hospital_organization_id = False
            return
        profiles = self.env["hospital.user.profile"].sudo().search(
            [("user_id", "in", self.ids), ("active", "=", True)]
        )
        profile_by_user = {profile.user_id.id: profile for profile in profiles}
        for user in self:
            profile = profile_by_user.get(user.id)
            user.hospital_organization_id = profile.hospital_id if profile else False


class HospitalActionMixin(models.AbstractModel):
    _name = "hospital.action.mixin"
    _description = "إجراءات سجلات المستشفى"

    def action_create_new(self):
        return {
            "type": "ir.actions.act_window",
            "name": _("إضافة جديد"),
            "res_model": self._name,
            "view_mode": "form",
            "target": "current",
            "context": {"form_view_initial_mode": "edit"},
        }

    def action_edit_record(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("تعديل"),
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "current",
            "context": {"form_view_initial_mode": "edit"},
        }

    def action_delete_record(self):
        self.ensure_one()
        self.unlink()
        return {"type": "ir.actions.client", "tag": "reload"}


class HospitalContractMixin(models.AbstractModel):
    _name = "hospital.contract.mixin"
    _description = "عقد التسجيل"

    registration_code = fields.Char(string="كود التسجيل", readonly=True, copy=False, tracking=True)
    contract_state = fields.Selection(
        [
            ("draft", "مسودة"),
            ("submitted", "بانتظار الموافقة"),
            ("approved", "تمت الموافقة"),
            ("rejected", "مرفوض"),
        ],
        string="حالة العقد",
        default="draft",
        required=True,
        tracking=True,
    )
    contract_date = fields.Date(string="تاريخ العقد")
    contract_expiry_date = fields.Date(string="تاريخ انتهاء العقد")
    contract_file = fields.Binary(string="ملف العقد", attachment=True)
    contract_filename = fields.Char(string="اسم ملف العقد")
    contract_notes = fields.Text(string="ملاحظات العقد")
    currency_id = fields.Many2one(
        "res.currency",
        string="العملة",
        default=lambda self: self.env.company.currency_id,
    )
    registration_fee = fields.Monetary(
        string="رسوم التسجيل",
        currency_field="currency_id",
        default=0.0,
        tracking=True,
    )
    payment_state = fields.Selection(
        [
            ("unpaid", "غير مدفوع"),
            ("paid", "مدفوع"),
            ("refunded", "تم رد المبلغ"),
        ],
        string="حالة السداد",
        default="unpaid",
        required=True,
        tracking=True,
    )
    payment_method = fields.Selection(
        [
            ("cash", "نقداً"),
            ("bank", "تحويل بنكي"),
            ("card", "بطاقة مصرفية"),
            ("mobile", "دفع إلكتروني"),
        ],
        string="طريقة السداد",
    )
    payment_reference = fields.Char(string="مرجع عملية السداد")
    payment_date = fields.Datetime(string="تاريخ السداد", readonly=True)
    payment_receipt = fields.Char(string="رقم إيصال السداد", readonly=True, copy=False)
    payment_confirmed_by = fields.Many2one(
        "res.users",
        string="تم تأكيد السداد بواسطة",
        readonly=True,
    )

    def _check_contract_approval_access(self):
        user = self.env.user
        if not (
            user.has_group("hospital_management.group_hospital_contract_approver")
            or user.has_group("hospital_management.group_hospital_admin")
            or user.has_group("base.group_system")
        ):
            raise ValidationError(_("ليس لديك صلاحية اعتماد أو رفض عقود التسجيل."))

    def action_submit_contract(self):
        for record in self:
            if not record.contract_file:
                raise ValidationError(_("يجب إرفاق عقد التسجيل قبل إرساله للموافقة."))
            if not record.contract_date:
                record.contract_date = fields.Date.today()
            record.contract_state = "submitted"
        return {"type": "ir.actions.client", "tag": "reload"}

    def action_confirm_registration_payment(self):
        self._check_contract_approval_access()
        sequence_codes = {
            "hospital.organization": "hospital.organization.payment",
            "hospital.pharmacy": "hospital.pharmacy.payment",
            "hospital.lab": "hospital.lab.payment",
        }
        for record in self:
            if record.registration_fee <= 0:
                raise ValidationError(_("يجب تحديد رسوم تسجيل أكبر من صفر قبل تأكيد السداد."))
            if not record.payment_method:
                raise ValidationError(_("يجب تحديد طريقة السداد."))
            if record.payment_method != "cash" and not record.payment_reference:
                raise ValidationError(_("يجب إدخال مرجع عملية السداد لطرق الدفع غير النقدية."))
            if not record.payment_receipt:
                record.payment_receipt = (
                    self.env["ir.sequence"].next_by_code(sequence_codes[self._name]) or "/"
                )
            record.write(
                {
                    "payment_state": "paid",
                    "payment_date": fields.Datetime.now(),
                    "payment_confirmed_by": self.env.user.id,
                }
            )
        return {"type": "ir.actions.client", "tag": "reload"}

    def action_refund_registration_payment(self):
        self._check_contract_approval_access()
        for record in self:
            if record.payment_state != "paid":
                raise ValidationError(_("لا توجد عملية سداد مؤكدة لردها."))
            if record.contract_state == "approved":
                raise ValidationError(_("لا يمكن رد السداد بعد اعتماد العقد قبل إلغاء الاعتماد."))
            record.payment_state = "refunded"
        return {"type": "ir.actions.client", "tag": "reload"}

    def action_print_registration_receipt(self):
        self.ensure_one()
        if self.payment_state != "paid":
            raise ValidationError(_("لا يمكن طباعة الإيصال قبل تأكيد السداد."))
        report_ids = {
            "hospital.pharmacy": "hospital_management.action_report_pharmacy_payment_receipt",
            "hospital.lab": "hospital_management.action_report_lab_payment_receipt",
        }
        if self._name not in report_ids:
            raise ValidationError(_("لا يوجد نموذج إيصال لهذه الجهة."))
        return self.env.ref(report_ids[self._name]).report_action(self)

    @api.constrains("registration_fee")
    def _check_registration_fee(self):
        for record in self:
            if record.registration_fee < 0:
                raise ValidationError(_("لا يمكن أن تكون رسوم التسجيل سالبة."))

    def action_approve_contract(self):
        self._check_contract_approval_access()
        sequence_codes = {
            "hospital.organization": "hospital.organization",
            "hospital.pharmacy": "hospital.pharmacy.registration",
            "hospital.lab": "hospital.lab.registration",
        }
        for record in self:
            if not record.contract_file:
                raise ValidationError(_("لا يمكن اعتماد التسجيل دون إرفاق العقد."))
            if record.payment_state != "paid":
                raise ValidationError(_("يجب تأكيد سداد رسوم التسجيل قبل اعتماد العقد."))
            if record.contract_state == "approved":
                continue
            if not record.registration_code:
                record.registration_code = self.env["ir.sequence"].next_by_code(sequence_codes[self._name]) or "/"
            if not record.contract_date:
                record.contract_date = fields.Date.today()
            record.contract_state = "approved"
            record.active = True
        return {"type": "ir.actions.client", "tag": "reload"}

    def action_reject_contract(self):
        self._check_contract_approval_access()
        self.write({"contract_state": "rejected", "active": False})
        return {"type": "ir.actions.client", "tag": "reload"}


class HospitalOrganization(models.Model):
    _name = "hospital.organization"
    _description = "المستشفى المسجل"
    _inherit = ["hospital.action.mixin", "hospital.contract.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "name"

    name = fields.Char(string="اسم المستشفى", required=True, tracking=True)
    user_id = fields.Many2one("res.users", string="مستخدم Odoo")
    area = fields.Char(string="المنطقة")
    address = fields.Text(string="العنوان")
    phone = fields.Char(string="رقم الهاتف")
    email = fields.Char(string="البريد الإلكتروني")
    active = fields.Boolean(string="نشط", default=True)
    doctor_ids = fields.One2many("hospital.doctor", "hospital_id", string="الأطباء")
    pharmacy_ids = fields.One2many("hospital.pharmacy", "hospital_id", string="الصيدليات التابعة")
    lab_ids = fields.One2many("hospital.lab", "hospital_id", string="المعامل التابعة")
    doctor_count = fields.Integer(string="عدد الأطباء", compute="_compute_network_counts")
    pharmacy_count = fields.Integer(string="عدد الصيدليات", compute="_compute_network_counts")
    lab_count = fields.Integer(string="عدد المعامل", compute="_compute_network_counts")
    available_medicine_count = fields.Integer(
        string="الأدوية المتوفرة",
        compute="_compute_network_counts",
    )

    _sql_constraints = [
        ("hospital_registration_code_unique", "unique(registration_code)", "كود تسجيل المستشفى مستخدم مسبقاً."),
    ]

    def _compute_network_counts(self):
        Stock = self.env["hospital.pharmacy.stock"]
        for hospital in self:
            hospital.doctor_count = len(hospital.doctor_ids.filtered("active"))
            hospital.pharmacy_count = len(
                hospital.pharmacy_ids.filtered(
                    lambda pharmacy: pharmacy.active and pharmacy.contract_state == "approved"
                )
            )
            hospital.lab_count = len(
                hospital.lab_ids.filtered(
                    lambda lab: lab.active and lab.contract_state == "approved"
                )
            )
            hospital.available_medicine_count = Stock.search_count(
                [
                    ("pharmacy_id.hospital_id", "=", hospital.id),
                    ("pharmacy_id.contract_state", "=", "approved"),
                    ("pharmacy_id.active", "=", True),
                    ("availability_state", "in", ("available", "low")),
                    ("quantity", ">", 0),
                ]
            )

    def action_view_hospital_medicines(self):
        self.ensure_one()
        tree_view = self.env.ref("hospital_management.view_hospital_available_medicine_tree")
        return {
            "type": "ir.actions.act_window",
            "name": _("الأدوية المتوفرة في صيدليات %s") % self.name,
            "res_model": "hospital.pharmacy.stock",
            "view_mode": "tree",
            "views": [(tree_view.id, "tree")],
            "domain": [
                ("pharmacy_id.hospital_id", "=", self.id),
                ("pharmacy_id.contract_state", "=", "approved"),
                ("pharmacy_id.active", "=", True),
                ("availability_state", "in", ("available", "low")),
                ("quantity", ">", 0),
            ],
            "context": {
                "create": False,
                "edit": False,
                "delete": False,
                "search_default_available": 1,
            },
        }


class HospitalSpecialty(models.Model):
    _name = "hospital.specialty"
    _inherit = "hospital.action.mixin"
    _description = "التخصص الطبي"
    _order = "name"

    name = fields.Char(string="اسم التخصص", required=True)
    active = fields.Boolean(string="نشط", default=True)


class HospitalDoctor(models.Model):
    _name = "hospital.doctor"
    _description = "الطبيب"
    _inherit = ["hospital.action.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "name"

    name = fields.Char(string="اسم الطبيب", required=True, tracking=True)
    hospital_id = fields.Many2one(
        "hospital.organization",
        string="المستشفى",
        domain="[('contract_state', '=', 'approved'), ('active', '=', True)]",
        tracking=True,
    )
    user_id = fields.Many2one("res.users", string="مستخدم Odoo")
    specialty_id = fields.Many2one("hospital.specialty", string="التخصص", required=True, tracking=True)
    phone = fields.Char(string="رقم الهاتف")
    consultation_fee = fields.Monetary(string="رسوم المقابلة", required=True, default=0.0, tracking=True)
    currency_id = fields.Many2one("res.currency", string="العملة", default=lambda self: self.env.company.currency_id)
    active = fields.Boolean(string="نشط", default=True)
    appointment_ids = fields.One2many("hospital.appointment", "doctor_id", string="المقابلات")
    appointment_count = fields.Integer(string="عدد المقابلات", compute="_compute_appointment_count")
    total_revenue = fields.Monetary(string="إجمالي الإيرادات", compute="_compute_total_revenue", currency_field="currency_id")

    _sql_constraints = [
        ("doctor_user_unique", "unique(user_id)", "لا يمكن ربط مستخدم Odoo بأكثر من طبيب."),
    ]

    def _compute_appointment_count(self):
        for doctor in self:
            doctor.appointment_count = len(doctor.appointment_ids)

    def _compute_total_revenue(self):
        for doctor in self:
            doctor.total_revenue = sum(
                doctor.appointment_ids.filtered(lambda appointment: appointment.payment_state == "paid").mapped("paid_amount")
            )

    def action_view_available_medicines(self):
        tree_view = self.env.ref("hospital_management.view_hospital_available_medicine_tree")
        return {
            "type": "ir.actions.act_window",
            "name": _("الأدوية المتوفرة في الصيدليات"),
            "res_model": "hospital.pharmacy.stock",
            "view_mode": "tree",
            "views": [(tree_view.id, "tree")],
            "domain": [
                ("pharmacy_id.contract_state", "=", "approved"),
                ("pharmacy_id.active", "=", True),
                ("availability_state", "in", ("available", "low")),
                ("quantity", ">", 0),
            ],
            "context": {
                "create": False,
                "edit": False,
                "delete": False,
                "search_default_available": 1,
            },
        }


class HospitalPatient(models.Model):
    _name = "hospital.patient"
    _description = "المريض"
    _inherit = ["hospital.action.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "name"

    name = fields.Char(string="اسم المريض", required=True, tracking=True)
    hospital_id = fields.Many2one(
        "hospital.organization",
        string="المستشفى",
        default=lambda self: self.env.user.hospital_organization_id,
        tracking=True,
    )
    phone = fields.Char(string="رقم الهاتف", required=True, tracking=True)
    age = fields.Integer(string="العمر")
    gender = fields.Selection(
        [("male", "ذكر"), ("female", "أنثى"), ("other", "آخر")],
        string="النوع",
        default="male",
    )
    partner_id = fields.Many2one("res.partner", string="جهة الاتصال المرتبطة")
    appointment_ids = fields.One2many("hospital.appointment", "patient_id", string="المقابلات")
    appointment_count = fields.Integer(string="عدد المقابلات", compute="_compute_appointment_count")

    def init(self):
        self.env.cr.execute(
            """
            UPDATE hospital_patient patient
               SET hospital_id = appointment.hospital_id
              FROM hospital_appointment appointment
             WHERE appointment.patient_id = patient.id
               AND patient.hospital_id IS NULL
               AND appointment.hospital_id IS NOT NULL
            """
        )

    def _compute_appointment_count(self):
        for patient in self:
            patient.appointment_count = len(patient.appointment_ids)

    @api.model_create_multi
    def create(self, vals_list):
        if (
            self.env.user.has_group("hospital_management.group_hospital_lab_user")
            or self.env.user.has_group("hospital_management.group_hospital_pharmacy_user")
        ) and not (
            self.env.user.has_group("hospital_management.group_hospital_admin")
            or self.env.user.has_group("base.group_system")
        ):
            raise ValidationError(_("مستخدم المعمل أو الصيدلية لا يستطيع إنشاء مرضى."))
        return super().create(vals_list)

    def write(self, vals):
        if (
            self.env.user.has_group("hospital_management.group_hospital_lab_user")
            or self.env.user.has_group("hospital_management.group_hospital_pharmacy_user")
        ) and not (
            self.env.user.has_group("hospital_management.group_hospital_admin")
            or self.env.user.has_group("base.group_system")
        ):
            raise ValidationError(_("مستخدم المعمل أو الصيدلية لا يستطيع تعديل بيانات المريض."))
        return super().write(vals)


class HospitalAppointment(models.Model):
    _name = "hospital.appointment"
    _description = "مقابلة المريض"
    _inherit = ["hospital.action.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "appointment_date desc, id desc"

    name = fields.Char(string="رقم المتابعة", default="/", readonly=True, copy=False, tracking=True)
    patient_id = fields.Many2one("hospital.patient", string="المريض", required=True, tracking=True)
    doctor_id = fields.Many2one("hospital.doctor", string="الطبيب", required=True, tracking=True)
    hospital_id = fields.Many2one(related="doctor_id.hospital_id", string="المستشفى", store=True, readonly=True)
    specialty_id = fields.Many2one(related="doctor_id.specialty_id", string="التخصص", store=True, readonly=True)
    appointment_date = fields.Datetime(string="موعد المقابلة", required=True, default=fields.Datetime.now, tracking=True)
    currency_id = fields.Many2one("res.currency", string="العملة", default=lambda self: self.env.company.currency_id)
    consultation_fee = fields.Monetary(string="رسوم المقابلة", related="doctor_id.consultation_fee", readonly=True, currency_field="currency_id")
    paid_amount = fields.Monetary(string="المبلغ المدفوع", currency_field="currency_id", tracking=True)
    payment_method = fields.Selection(
        [("cash", "نقداً"), ("bank", "تحويل بنكي"), ("card", "بطاقة مصرفية"), ("mobile", "دفع إلكتروني")],
        string="طريقة الدفع",
        default="cash",
        tracking=True,
    )
    payment_state = fields.Selection(
        [("draft", "غير مدفوع"), ("paid", "مدفوع"), ("refunded", "تم رد المبلغ")],
        string="حالة الدفع",
        default="draft",
        tracking=True,
    )
    payment_reference = fields.Char(string="مرجع السداد", tracking=True)
    payment_date = fields.Datetime(string="تاريخ اعتماد السداد", readonly=True, tracking=True)
    payment_confirmed_by = fields.Many2one(
        "res.users",
        string="اعتمد السداد بواسطة",
        readonly=True,
        tracking=True,
    )
    state = fields.Selection(
        [
            ("booked", "محجوز"),
            ("paid", "مدفوع"),
            ("in_consultation", "قيد المقابلة"),
            ("lab_requested", "تم طلب فحص"),
            ("lab_done", "اكتمل الفحص"),
            ("prescribed", "تمت كتابة الوصفة"),
            ("done", "مكتمل"),
            ("cancelled", "ملغي"),
        ],
        string="حالة المقابلة",
        default="booked",
        tracking=True,
    )
    diagnosis = fields.Text(string="التشخيص", tracking=True)
    treatment_plan = fields.Text(string="الخطة العلاجية", tracking=True)
    lab_order_ids = fields.One2many("hospital.lab.order", "appointment_id", string="طلبات الفحص")
    prescription_ids = fields.One2many("hospital.prescription", "appointment_id", string="الوصفات الطبية")
    medical_report_ids = fields.One2many("hospital.medical.report", "appointment_id", string="التقارير الطبية")
    lab_order_count = fields.Integer(string="عدد طلبات الفحص", compute="_compute_counts")
    prescription_count = fields.Integer(string="عدد الوصفات", compute="_compute_counts")
    report_count = fields.Integer(string="عدد التقارير", compute="_compute_counts")

    @api.model_create_multi
    def create(self, vals_list):
        if (
            self.env.user.has_group("hospital_management.group_hospital_lab_user")
            or self.env.user.has_group("hospital_management.group_hospital_pharmacy_user")
        ) and not (
            self.env.user.has_group("hospital_management.group_hospital_admin")
            or self.env.user.has_group("base.group_system")
        ):
            raise ValidationError(_("مستخدم المعمل أو الصيدلية لا يستطيع إنشاء مقابلات."))
        for vals in vals_list:
            vals["name"] = "/"
            if vals.get("doctor_id"):
                doctor = self.env["hospital.doctor"].browse(vals["doctor_id"])
                if not vals.get("paid_amount"):
                    vals["paid_amount"] = doctor.consultation_fee
                patient = self.env["hospital.patient"].browse(vals.get("patient_id"))
                if patient and not patient.hospital_id:
                    patient.hospital_id = doctor.hospital_id.id
        return super().create(vals_list)

    @api.onchange("doctor_id")
    def _onchange_doctor_id(self):
        if self.doctor_id:
            self.paid_amount = self.doctor_id.consultation_fee

    def _compute_counts(self):
        for appointment in self:
            appointment.lab_order_count = len(appointment.lab_order_ids)
            appointment.prescription_count = len(appointment.prescription_ids)
            appointment.report_count = len(appointment.medical_report_ids)

    def action_confirm_payment(self):
        for appointment in self:
            if not (
                self.env.user.has_group("hospital_management.group_hospital_accountant")
                or self.env.user.has_group("hospital_management.group_hospital_admin")
                or self.env.user.has_group("base.group_system")
            ):
                raise ValidationError(_("اعتماد السداد متاح لقسم الحسابات فقط."))
            if appointment.payment_state == "paid":
                continue
            if appointment.paid_amount < appointment.consultation_fee:
                raise ValidationError(_("المبلغ المسدد يجب ألا يقل عن رسوم المقابلة."))
            if not appointment.payment_method:
                raise ValidationError(_("يجب تحديد طريقة الدفع."))
            if appointment.payment_method != "cash" and not appointment.payment_reference:
                raise ValidationError(_("يجب إدخال مرجع السداد لطرق الدفع غير النقدية."))
            tracking_code = appointment.name
            if not tracking_code or tracking_code == "/":
                tracking_code = self.env["ir.sequence"].next_by_code("hospital.appointment") or "/"
            appointment.write(
                {
                    "name": tracking_code,
                    "payment_state": "paid",
                    "payment_date": fields.Datetime.now(),
                    "payment_confirmed_by": self.env.user.id,
                    "state": "paid",
                }
            )

    def action_start_consultation(self):
        if any(appointment.payment_state != "paid" for appointment in self):
            raise ValidationError(_("لا يمكن بدء المقابلة قبل اعتماد السداد من قسم الحسابات."))
        self.write({"state": "in_consultation"})

    def action_done(self):
        self.write({"state": "done"})

    def action_cancel(self):
        self.write({"state": "cancelled"})

    def write(self, vals):
        payment_fields = {
            "payment_state",
            "payment_date",
            "payment_confirmed_by",
        }
        if payment_fields.intersection(vals) and not (
            self.env.user.has_group("hospital_management.group_hospital_accountant")
            or self.env.user.has_group("hospital_management.group_hospital_admin")
            or self.env.user.has_group("base.group_system")
        ):
            raise ValidationError(_("تعديل بيانات سداد المقابلة متاح لقسم الحسابات فقط."))
        if (
            self.env.user.has_group("hospital_management.group_hospital_lab_user")
            or self.env.user.has_group("hospital_management.group_hospital_pharmacy_user")
        ) and not (
            self.env.user.has_group("hospital_management.group_hospital_admin")
            or self.env.user.has_group("base.group_system")
        ):
            raise ValidationError(_("مستخدم المعمل أو الصيدلية لا يستطيع تعديل بيانات المقابلة."))
        return super().write(vals)

    def action_view_available_medicines(self):
        self.ensure_one()
        return self.doctor_id.action_view_available_medicines()

    @api.constrains("paid_amount")
    def _check_paid_amount(self):
        for appointment in self:
            if appointment.paid_amount < 0:
                raise ValidationError(_("لا يمكن أن يكون المبلغ المدفوع سالباً."))


class HospitalLabTest(models.Model):
    _name = "hospital.lab.test"
    _inherit = "hospital.action.mixin"
    _description = "الفحص الطبي"
    _order = "name"

    name = fields.Char(string="اسم الفحص", required=True)
    price = fields.Monetary(string="السعر", default=0.0)
    currency_id = fields.Many2one("res.currency", string="العملة", default=lambda self: self.env.company.currency_id)
    active = fields.Boolean(string="نشط", default=True)


class HospitalLab(models.Model):
    _name = "hospital.lab"
    _description = "المعمل"
    _inherit = ["hospital.action.mixin", "hospital.contract.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "name"

    name = fields.Char(string="اسم المعمل", required=True, tracking=True)
    hospital_id = fields.Many2one(
        "hospital.organization",
        string="المستشفى التابع له",
        domain="[('contract_state', '=', 'approved'), ('active', '=', True)]",
        tracking=True,
    )
    user_id = fields.Many2one("res.users", string="مستخدم Odoo")
    area = fields.Char(string="المنطقة")
    phone = fields.Char(string="رقم الهاتف")
    test_ids = fields.Many2many("hospital.lab.test", string="الفحوصات المتوفرة")
    availability_line_ids = fields.One2many("hospital.lab.test.availability", "lab_id", string="توفر الفحوصات")
    active = fields.Boolean(string="نشط", default=True)

    _sql_constraints = [
        ("lab_registration_code_unique", "unique(registration_code)", "كود تسجيل المعمل مستخدم مسبقاً."),
        ("lab_user_unique", "unique(user_id)", "لا يمكن ربط مستخدم Odoo بأكثر من معمل."),
    ]

    def action_view_available_tests(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("الفحوصات المتوفرة في %s") % self.name,
            "res_model": "hospital.lab.test.availability",
            "view_mode": "tree,form",
            "domain": [("lab_id", "=", self.id), ("available", "=", True)],
            "context": {"default_lab_id": self.id},
        }


class HospitalLabTestAvailability(models.Model):
    _name = "hospital.lab.test.availability"
    _description = "توفر الفحص في المعمل"
    _order = "lab_id, test_id"

    lab_id = fields.Many2one("hospital.lab", string="المعمل", required=True, ondelete="cascade")
    test_id = fields.Many2one("hospital.lab.test", string="الفحص", required=True)
    available = fields.Boolean(string="متوفر", default=True)
    daily_capacity = fields.Integer(string="السعة اليومية", default=1)
    price = fields.Monetary(string="سعر الفحص")
    currency_id = fields.Many2one("res.currency", string="العملة", default=lambda self: self.env.company.currency_id)
    notes = fields.Char(string="ملاحظات")

    _sql_constraints = [
        ("lab_test_unique", "unique(lab_id, test_id)", "تمت إضافة هذا الفحص للمعمل مسبقاً."),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for record in records.filtered("available"):
            record.lab_id.test_ids = [(4, record.test_id.id)]
        return records

    def write(self, vals):
        old_pairs = [(record.lab_id, record.test_id) for record in self]
        result = super().write(vals)
        for lab, test in old_pairs:
            still_available = self.search_count(
                [("lab_id", "=", lab.id), ("test_id", "=", test.id), ("available", "=", True)]
            )
            if not still_available and test in lab.test_ids:
                lab.test_ids = [(3, test.id)]
        for record in self:
            if record.available:
                record.lab_id.test_ids = [(4, record.test_id.id)]
            elif record.test_id in record.lab_id.test_ids:
                record.lab_id.test_ids = [(3, record.test_id.id)]
        return result

    def unlink(self):
        Availability = self.env["hospital.lab.test.availability"]
        pairs = [(record.lab_id, record.test_id) for record in self]
        result = super().unlink()
        for lab, test in pairs:
            remaining = Availability.search_count(
                [("lab_id", "=", lab.id), ("test_id", "=", test.id), ("available", "=", True)]
            )
            if not remaining and test in lab.test_ids:
                lab.test_ids = [(3, test.id)]
        return result


class HospitalLabOrder(models.Model):
    _name = "hospital.lab.order"
    _description = "طلب فحص"
    _inherit = ["hospital.action.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "request_date desc, id desc"

    name = fields.Char(string="رقم طلب الفحص", default="/", readonly=True, copy=False)
    appointment_id = fields.Many2one("hospital.appointment", string="المقابلة", required=True, ondelete="cascade", tracking=True)
    hospital_id = fields.Many2one(
        related="appointment_id.hospital_id",
        string="المستشفى",
        store=True,
        readonly=True,
    )
    patient_id = fields.Many2one(related="appointment_id.patient_id", string="المريض", store=True, readonly=True)
    doctor_id = fields.Many2one(related="appointment_id.doctor_id", string="الطبيب", store=True, readonly=True)
    test_id = fields.Many2one("hospital.lab.test", string="الفحص", required=True, tracking=True)
    available_lab_ids = fields.Many2many(
        "hospital.lab",
        string="المعامل المتاحة",
        compute="_compute_available_lab_ids",
    )
    lab_id = fields.Many2one("hospital.lab", string="المعمل", required=True, tracking=True)
    request_date = fields.Datetime(string="تاريخ الطلب", default=fields.Datetime.now)
    result_date = fields.Datetime(string="تاريخ النتيجة")
    result_choice = fields.Selection(
        [
            ("normal", "طبيعي"),
            ("abnormal", "غير طبيعي"),
            ("positive", "موجب"),
            ("negative", "سالب"),
            ("inconclusive", "غير حاسم"),
            ("other", "أخرى"),
        ],
        string="النتيجة السريعة",
        tracking=True,
    )
    result = fields.Text(string="تفاصيل إضافية للنتيجة", tracking=True)
    currency_id = fields.Many2one(
        "res.currency",
        string="العملة",
        default=lambda self: self.env.company.currency_id,
    )
    test_fee = fields.Monetary(
        string="رسوم الفحص",
        currency_field="currency_id",
        tracking=True,
    )
    paid_amount = fields.Monetary(
        string="المبلغ المسدد",
        currency_field="currency_id",
        tracking=True,
    )
    payment_method = fields.Selection(
        [("cash", "نقداً"), ("bank", "تحويل بنكي"), ("card", "بطاقة مصرفية"), ("mobile", "دفع إلكتروني")],
        string="طريقة الدفع",
        default="cash",
        tracking=True,
    )
    payment_state = fields.Selection(
        [("draft", "غير مدفوع"), ("paid", "مدفوع"), ("refunded", "تم رد المبلغ")],
        string="حالة سداد الفحص",
        default="draft",
        tracking=True,
    )
    payment_reference = fields.Char(string="مرجع سداد الفحص", tracking=True)
    payment_date = fields.Datetime(string="تاريخ اعتماد سداد الفحص", readonly=True, tracking=True)
    payment_confirmed_by = fields.Many2one(
        "res.users",
        string="اعتمد سداد الفحص بواسطة",
        readonly=True,
        tracking=True,
    )
    state = fields.Selection(
        [("draft", "مسودة"), ("requested", "مطلوب"), ("done", "تم إرسال النتيجة"), ("cancelled", "ملغي")],
        string="الحالة",
        default="requested",
        tracking=True,
    )

    @api.depends("test_id")
    def _compute_available_lab_ids(self):
        Lab = self.env["hospital.lab"]
        Availability = self.env["hospital.lab.test.availability"]
        approved_domain = [("contract_state", "=", "approved"), ("active", "=", True)]
        for order in self:
            if not order.test_id:
                order.available_lab_ids = Lab.search(approved_domain)
                continue
            availability_lines = Availability.search(
                [("test_id", "=", order.test_id.id), ("available", "=", True)]
            )
            availability_labs = availability_lines.mapped("lab_id").filtered(
                lambda lab: lab.contract_state == "approved" and lab.active
            )
            legacy_labs = Lab.search(
                approved_domain + [("test_ids", "in", [order.test_id.id])]
            )
            order.available_lab_ids = availability_labs | legacy_labs

    @api.model_create_multi
    def create(self, vals_list):
        if (
            self.env.user.has_group("hospital_management.group_hospital_lab_user")
            or self.env.user.has_group("hospital_management.group_hospital_pharmacy_user")
        ) and not (
            self.env.user.has_group("hospital_management.group_hospital_admin")
            or self.env.user.has_group("base.group_system")
        ):
            raise ValidationError(_("مستخدم المعمل أو الصيدلية لا يستطيع إنشاء طلب فحص."))
        for vals in vals_list:
            if vals.get("name", "/") == "/":
                vals["name"] = self.env["ir.sequence"].next_by_code("hospital.lab.order") or "/"
            appointment = self.env["hospital.appointment"].browse(vals.get("appointment_id"))
            if appointment and appointment.payment_state != "paid":
                raise ValidationError(_("لا يمكن إنشاء طلب فحص قبل اعتماد سداد المقابلة."))
            if vals.get("test_id") and vals.get("lab_id") and not vals.get("test_fee"):
                availability = self.env["hospital.lab.test.availability"].search(
                    [
                        ("lab_id", "=", vals["lab_id"]),
                        ("test_id", "=", vals["test_id"]),
                        ("available", "=", True),
                    ],
                    limit=1,
                )
                test = self.env["hospital.lab.test"].browse(vals["test_id"])
                vals["test_fee"] = availability.price or test.price
            if not vals.get("paid_amount"):
                vals["paid_amount"] = vals.get("test_fee", 0.0)
        records = super().create(vals_list)
        records.mapped("appointment_id").write({"state": "lab_requested"})
        return records

    @api.constrains("test_id", "lab_id")
    def _check_lab_has_test(self):
        for order in self:
            if order.test_id and order.lab_id:
                available = self.env["hospital.lab.test.availability"].search_count(
                    [
                        ("lab_id", "=", order.lab_id.id),
                        ("test_id", "=", order.test_id.id),
                        ("available", "=", True),
                    ]
                )
                legacy_available = order.test_id in order.lab_id.test_ids
                if order.lab_id.contract_state != "approved" or not (available or legacy_available):
                    raise ValidationError(_("المعمل المحدد غير معتمد أو لا يوفر هذا الفحص حالياً."))

    @api.onchange("test_id")
    def _onchange_test_id(self):
        self.lab_id = False
        self.test_fee = self.test_id.price
        self.paid_amount = self.test_fee
        self._compute_available_lab_ids()
        return {"domain": {"lab_id": [("id", "in", self.available_lab_ids.ids)]}}

    @api.onchange("lab_id")
    def _onchange_lab_id(self):
        if self.lab_id and self.test_id:
            availability = self.env["hospital.lab.test.availability"].search(
                [
                    ("lab_id", "=", self.lab_id.id),
                    ("test_id", "=", self.test_id.id),
                    ("available", "=", True),
                ],
                limit=1,
            )
            self.test_fee = availability.price or self.test_id.price
            self.paid_amount = self.test_fee

    def action_confirm_lab_payment(self):
        for order in self:
            if not (
                self.env.user.has_group("hospital_management.group_hospital_accountant")
                or self.env.user.has_group("hospital_management.group_hospital_admin")
                or self.env.user.has_group("base.group_system")
            ):
                raise ValidationError(_("اعتماد سداد الفحص متاح لقسم الحسابات فقط."))
            if order.payment_state == "paid":
                continue
            if order.paid_amount < order.test_fee:
                raise ValidationError(_("المبلغ المسدد يجب ألا يقل عن رسوم الفحص."))
            if not order.payment_method:
                raise ValidationError(_("يجب تحديد طريقة دفع رسوم الفحص."))
            if order.payment_method != "cash" and not order.payment_reference:
                raise ValidationError(_("يجب إدخال مرجع السداد لطرق الدفع غير النقدية."))
            order.write(
                {
                    "payment_state": "paid",
                    "payment_date": fields.Datetime.now(),
                    "payment_confirmed_by": self.env.user.id,
                }
            )

    def action_view_lab_tests(self):
        self.ensure_one()
        if not self.lab_id:
            raise ValidationError(_("اختر المعمل أولاً."))
        return self.lab_id.action_view_available_tests()

    def action_send_result(self):
        for order in self:
            if order.appointment_id.payment_state != "paid":
                raise ValidationError(_("يجب اعتماد سداد رسوم المقابلة أولاً."))
            if order.payment_state != "paid":
                raise ValidationError(_("يجب اعتماد سداد رسوم الفحص من قسم الحسابات قبل اعتماد النتيجة."))
            if not order.result_choice and not order.result:
                raise ValidationError(_("اختر النتيجة السريعة أو أدخل تفاصيل النتيجة قبل اعتمادها."))
            if order.result_choice == "other" and not order.result:
                raise ValidationError(_("يجب إدخال تفاصيل النتيجة عند اختيار «أخرى»."))
            order.write(
                {
                    "state": "done",
                    "result_date": fields.Datetime.now(),
                }
            )
            order.appointment_id.sudo().write({"state": "lab_done"})

    def write(self, vals):
        payment_fields = {
            "payment_state",
            "payment_date",
            "payment_confirmed_by",
        }
        if payment_fields.intersection(vals) and not (
            self.env.user.has_group("hospital_management.group_hospital_accountant")
            or self.env.user.has_group("hospital_management.group_hospital_admin")
            or self.env.user.has_group("base.group_system")
        ):
            raise ValidationError(_("تعديل بيانات سداد الفحص متاح لقسم الحسابات فقط."))
        if (
            self.env.user.has_group("hospital_management.group_hospital_lab_user")
            and not self.env.user.has_group("hospital_management.group_hospital_admin")
            and not self.env.user.has_group("base.group_system")
        ):
            allowed_fields = {"result_choice", "result", "result_date", "state"}
            if set(vals) - allowed_fields:
                raise ValidationError(_("مستخدم المعمل يستطيع تعديل نتيجة الفحص وحالته فقط."))
        return super().write(vals)


class HospitalPharmacy(models.Model):
    _name = "hospital.pharmacy"
    _description = "الصيدلية"
    _inherit = ["hospital.action.mixin", "hospital.contract.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "name"

    name = fields.Char(string="اسم الصيدلية", required=True, tracking=True)
    hospital_id = fields.Many2one(
        "hospital.organization",
        string="المستشفى التابعة له",
        domain="[('contract_state', '=', 'approved'), ('active', '=', True)]",
        tracking=True,
    )
    user_id = fields.Many2one("res.users", string="مستخدم Odoo")
    area = fields.Char(string="المنطقة")
    phone = fields.Char(string="رقم الهاتف")
    stock_ids = fields.One2many("hospital.pharmacy.stock", "pharmacy_id", string="مخزون الأدوية")
    active = fields.Boolean(string="نشط", default=True)

    _sql_constraints = [
        ("pharmacy_registration_code_unique", "unique(registration_code)", "كود تسجيل الصيدلية مستخدم مسبقاً."),
        ("pharmacy_user_unique", "unique(user_id)", "لا يمكن ربط مستخدم Odoo بأكثر من صيدلية."),
    ]

    def action_view_available_stock(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("الأدوية المتوفرة في %s") % self.name,
            "res_model": "hospital.pharmacy.stock",
            "view_mode": "tree,form",
            "domain": [
                ("pharmacy_id", "=", self.id),
                ("quantity", ">", 0),
                "|",
                ("expiry_date", "=", False),
                ("expiry_date", ">=", fields.Date.today()),
            ],
            "context": {"default_pharmacy_id": self.id},
        }


class HospitalMedicine(models.Model):
    _name = "hospital.medicine"
    _inherit = "hospital.action.mixin"
    _description = "الدواء"
    _order = "name"

    name = fields.Char(string="اسم الدواء", required=True)
    generic_name = fields.Char(string="الاسم العلمي")
    medicine_type = fields.Selection(
        [
            ("tablet", "أقراص"),
            ("capsule", "كبسولات"),
            ("syrup", "شراب"),
            ("injection", "حقن"),
            ("cream", "كريم أو مرهم"),
            ("drops", "قطرات"),
            ("other", "أخرى"),
        ],
        string="نوع الدواء",
        required=True,
        default="tablet",
    )
    strength = fields.Char(string="التركيز")
    active = fields.Boolean(string="نشط", default=True)


class HospitalPharmacyStock(models.Model):
    _name = "hospital.pharmacy.stock"
    _description = "مخزون دواء الصيدلية"
    _order = "pharmacy_id, medicine_id, expiry_date"

    pharmacy_id = fields.Many2one("hospital.pharmacy", string="الصيدلية", required=True, ondelete="cascade")
    hospital_id = fields.Many2one(
        related="pharmacy_id.hospital_id",
        string="المستشفى",
        store=True,
        readonly=True,
    )
    pharmacy_area = fields.Char(related="pharmacy_id.area", string="المنطقة", readonly=True)
    pharmacy_phone = fields.Char(related="pharmacy_id.phone", string="هاتف الصيدلية", readonly=True)
    pharmacy_registration_code = fields.Char(
        related="pharmacy_id.registration_code",
        string="كود الصيدلية",
        readonly=True,
    )
    medicine_id = fields.Many2one("hospital.medicine", string="الدواء", required=True)
    medicine_type = fields.Selection(related="medicine_id.medicine_type", string="نوع الدواء", store=True, readonly=True)
    quantity = fields.Float(string="الكمية المتوفرة", required=True, default=0)
    unit = fields.Char(string="وحدة القياس", default="عبوة")
    batch_number = fields.Char(string="رقم التشغيلة")
    expiry_date = fields.Date(string="تاريخ الصلاحية")
    sale_price = fields.Monetary(string="سعر البيع")
    currency_id = fields.Many2one("res.currency", string="العملة", default=lambda self: self.env.company.currency_id)
    availability_state = fields.Selection(
        [
            ("available", "متوفر"),
            ("low", "كمية منخفضة"),
            ("out", "غير متوفر"),
            ("expired", "منتهي الصلاحية"),
        ],
        string="حالة التوفر",
        compute="_compute_availability_state",
        store=True,
    )

    @api.depends("quantity", "expiry_date")
    def _compute_availability_state(self):
        today = fields.Date.today()
        for stock in self:
            if stock.expiry_date and stock.expiry_date < today:
                stock.availability_state = "expired"
            elif stock.quantity <= 0:
                stock.availability_state = "out"
            elif stock.quantity <= 5:
                stock.availability_state = "low"
            else:
                stock.availability_state = "available"

    @api.constrains("quantity")
    def _check_quantity(self):
        for stock in self:
            if stock.quantity < 0:
                raise ValidationError(_("لا يمكن أن تكون كمية الدواء سالبة."))


class HospitalPrescription(models.Model):
    _name = "hospital.prescription"
    _description = "الوصفة الطبية"
    _inherit = ["hospital.action.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "create_date desc, id desc"

    name = fields.Char(string="رقم الوصفة", default="/", readonly=True, copy=False)
    appointment_id = fields.Many2one("hospital.appointment", string="المقابلة", required=True, ondelete="cascade", tracking=True)
    hospital_id = fields.Many2one(
        related="appointment_id.hospital_id",
        string="المستشفى",
        store=True,
        readonly=True,
    )
    patient_id = fields.Many2one(related="appointment_id.patient_id", string="المريض", store=True, readonly=True)
    doctor_id = fields.Many2one(related="appointment_id.doctor_id", string="الطبيب", store=True, readonly=True)
    pharmacy_id = fields.Many2one(
        "hospital.pharmacy",
        string="الصيدلية",
        domain="[('contract_state', '=', 'approved'), ('active', '=', True)]",
        tracking=True,
    )
    medication = fields.Text(string="الأدوية والجرعات", required=True, tracking=True)
    state = fields.Selection(
        [("draft", "مسودة"), ("sent", "مرسلة للصيدلية"), ("partial", "صرف جزئي"), ("dispensed", "تم الصرف"), ("unavailable", "غير متوفر")],
        string="حالة الصرف",
        default="sent",
        tracking=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        if (
            self.env.user.has_group("hospital_management.group_hospital_lab_user")
            or self.env.user.has_group("hospital_management.group_hospital_pharmacy_user")
        ) and not (
            self.env.user.has_group("hospital_management.group_hospital_admin")
            or self.env.user.has_group("base.group_system")
        ):
            raise ValidationError(_("مستخدم المعمل أو الصيدلية لا يستطيع إنشاء وصفة طبية."))
        for vals in vals_list:
            if vals.get("name", "/") == "/":
                vals["name"] = self.env["ir.sequence"].next_by_code("hospital.prescription") or "/"
        records = super().create(vals_list)
        records.mapped("appointment_id").write({"state": "prescribed"})
        return records

    def action_dispense(self):
        self.write({"state": "dispensed"})

    def action_view_pharmacy_stock(self):
        self.ensure_one()
        if not self.pharmacy_id:
            raise ValidationError(_("اختر الصيدلية أولاً."))
        return self.pharmacy_id.action_view_available_stock()

    def write(self, vals):
        if (
            self.env.user.has_group("hospital_management.group_hospital_pharmacy_user")
            and not self.env.user.has_group("hospital_management.group_hospital_admin")
            and not self.env.user.has_group("base.group_system")
        ):
            if set(vals) - {"state"}:
                raise ValidationError(_("مستخدم الصيدلية يستطيع تعديل حالة صرف الوصفة فقط."))
        return super().write(vals)


class HospitalMedicalReport(models.Model):
    _name = "hospital.medical.report"
    _description = "التقرير الطبي"
    _inherit = ["hospital.action.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "report_date desc, id desc"

    name = fields.Char(string="رقم التقرير", default="/", readonly=True, copy=False)
    appointment_id = fields.Many2one("hospital.appointment", string="المقابلة", required=True, ondelete="cascade", tracking=True)
    hospital_id = fields.Many2one(
        related="appointment_id.hospital_id",
        string="المستشفى",
        store=True,
        readonly=True,
    )
    patient_id = fields.Many2one(related="appointment_id.patient_id", string="المريض", store=True, readonly=True)
    doctor_id = fields.Many2one(related="appointment_id.doctor_id", string="الطبيب", store=True, readonly=True)
    report_date = fields.Datetime(string="تاريخ التقرير", default=fields.Datetime.now)
    diagnosis = fields.Text(string="التشخيص", required=True)
    lab_summary = fields.Text(string="ملخص نتائج الفحوصات")
    treatment = fields.Text(string="العلاج")
    recommendations = fields.Text(string="التوصيات")
    state = fields.Selection([("draft", "مسودة"), ("confirmed", "معتمد")], string="الحالة", default="draft", tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "/") == "/":
                vals["name"] = self.env["ir.sequence"].next_by_code("hospital.medical.report") or "/"
        return super().create(vals_list)

    @api.onchange("appointment_id")
    def _onchange_appointment_id(self):
        if self.appointment_id:
            self.diagnosis = self.appointment_id.diagnosis
            self.treatment = self.appointment_id.treatment_plan
            results = self.appointment_id.lab_order_ids.filtered(lambda order: order.state == "done")
            self.lab_summary = "\n".join("%s: %s" % (order.test_id.name, order.result or "") for order in results)

    def action_confirm(self):
        self.write({"state": "confirmed"})


class HospitalUserProfile(models.Model):
    _name = "hospital.user.profile"
    _inherit = "hospital.action.mixin"
    _description = "مستخدم نظام المستشفى"
    _order = "name"

    name = fields.Char(string="اسم المستخدم", required=True)
    user_id = fields.Many2one("res.users", string="مستخدم Odoo", required=True, ondelete="cascade")
    hospital_id = fields.Many2one("hospital.organization", string="المستشفى")
    registration_code = fields.Char(string="كود تسجيل الجهة")
    role = fields.Selection(
        [
            ("admin", "إدارة المستشفى"),
            ("doctor", "طبيب"),
            ("lab", "معمل"),
            ("pharmacy", "صيدلية"),
            ("reception", "استقبال"),
            ("accountant", "قسم الحسابات"),
        ],
        string="الدور",
        required=True,
    )
    doctor_id = fields.Many2one("hospital.doctor", string="الطبيب")
    lab_id = fields.Many2one("hospital.lab", string="المعمل")
    pharmacy_id = fields.Many2one("hospital.pharmacy", string="الصيدلية")
    active = fields.Boolean(string="نشط", default=True)

    _sql_constraints = [
        ("hospital_user_profile_unique", "unique(user_id)", "يوجد ملف مستخدم مستشفى لهذا الحساب مسبقاً."),
    ]

    def init(self):
        self.env.cr.execute(
            """
            UPDATE hospital_user_profile profile
               SET hospital_id = COALESCE(
                   profile.hospital_id,
                   (SELECT doctor.hospital_id
                      FROM hospital_doctor doctor
                     WHERE doctor.id = profile.doctor_id),
                   (SELECT lab.hospital_id
                      FROM hospital_lab lab
                     WHERE lab.id = profile.lab_id),
                   (SELECT pharmacy.hospital_id
                      FROM hospital_pharmacy pharmacy
                     WHERE pharmacy.id = profile.pharmacy_id)
               )
             WHERE profile.hospital_id IS NULL
            """
        )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._complete_entity_values(vals)
        profiles = super().create(vals_list)
        profiles._sync_odoo_user_role()
        return profiles

    def write(self, vals):
        result = super().write(vals)
        if not self.env.context.get("skip_hospital_profile_completion"):
            for profile in self:
                completed = {}
                profile._complete_entity_values(completed, profile=profile)
                changes = {}
                if "hospital_id" in completed and profile.hospital_id.id != completed["hospital_id"]:
                    changes["hospital_id"] = completed["hospital_id"]
                if "registration_code" in completed and profile.registration_code != completed["registration_code"]:
                    changes["registration_code"] = completed["registration_code"]
                if changes:
                    super(HospitalUserProfile, profile.with_context(
                        skip_hospital_profile_completion=True
                    )).write(changes)
        if {
            "user_id",
            "role",
            "doctor_id",
            "lab_id",
            "pharmacy_id",
            "hospital_id",
            "active",
        } & set(vals):
            self._sync_odoo_user_role()
        return result

    @api.model
    def _complete_entity_values(self, vals, profile=None):
        role = vals.get("role") or (profile.role if profile else False)
        doctor_id = vals.get("doctor_id") or (profile.doctor_id.id if profile else False)
        lab_id = vals.get("lab_id") or (profile.lab_id.id if profile else False)
        pharmacy_id = vals.get("pharmacy_id") or (profile.pharmacy_id.id if profile else False)
        hospital_id = vals.get("hospital_id") or (profile.hospital_id.id if profile else False)

        if role == "doctor" and doctor_id:
            doctor = self.env["hospital.doctor"].browse(doctor_id)
            vals["hospital_id"] = doctor.hospital_id.id
            vals["registration_code"] = doctor.hospital_id.registration_code
        elif role == "lab" and lab_id:
            lab = self.env["hospital.lab"].browse(lab_id)
            vals["hospital_id"] = lab.hospital_id.id
            vals["registration_code"] = lab.registration_code
        elif role == "pharmacy" and pharmacy_id:
            pharmacy = self.env["hospital.pharmacy"].browse(pharmacy_id)
            vals["hospital_id"] = pharmacy.hospital_id.id
            vals["registration_code"] = pharmacy.registration_code
        elif role in ("admin", "reception", "accountant") and hospital_id:
            hospital = self.env["hospital.organization"].browse(hospital_id)
            vals["registration_code"] = hospital.registration_code
        return vals

    def _sync_odoo_user_role(self):
        doctor_group = self.env.ref("hospital_management.group_hospital_doctor")
        lab_group = self.env.ref("hospital_management.group_hospital_lab_user")
        pharmacy_group = self.env.ref("hospital_management.group_hospital_pharmacy_user")
        hospital_admin_group = self.env.ref("hospital_management.group_hospital_admin")
        reception_group = self.env.ref("hospital_management.group_hospital_reception")
        accountant_group = self.env.ref("hospital_management.group_hospital_accountant")
        operational_groups = (
            doctor_group,
            lab_group,
            pharmacy_group,
            hospital_admin_group,
            reception_group,
            accountant_group,
        )
        for profile in self:
            user = profile.user_id
            if not user:
                continue
            user.write({"groups_id": [(3, group.id) for group in operational_groups]})
            linked_hospital = profile.hospital_id
            if profile.role == "doctor" and profile.active:
                user.write({"groups_id": [(4, doctor_group.id)]})
                if profile.doctor_id:
                    profile.doctor_id.user_id = user.id
                    linked_hospital = profile.doctor_id.hospital_id
            elif profile.role == "lab" and profile.active:
                user.write({"groups_id": [(4, lab_group.id)]})
                if profile.lab_id:
                    profile.lab_id.user_id = user.id
                    linked_hospital = profile.lab_id.hospital_id
            elif profile.role == "pharmacy" and profile.active:
                user.write({"groups_id": [(4, pharmacy_group.id)]})
                if profile.pharmacy_id:
                    profile.pharmacy_id.user_id = user.id
                    linked_hospital = profile.pharmacy_id.hospital_id
            elif profile.role == "admin" and profile.active:
                user.write({"groups_id": [(4, hospital_admin_group.id)]})
            elif profile.role == "reception" and profile.active:
                user.write({"groups_id": [(4, reception_group.id)]})
            elif profile.role == "accountant" and profile.active:
                user.write({"groups_id": [(4, accountant_group.id)]})
            if linked_hospital and profile.hospital_id != linked_hospital:
                profile.with_context(
                    skip_hospital_profile_completion=True
                ).hospital_id = linked_hospital.id

    def action_apply_user_role(self):
        self._sync_odoo_user_role()
        return {"type": "ir.actions.client", "tag": "reload"}

    @api.onchange("role", "hospital_id", "doctor_id", "lab_id", "pharmacy_id")
    def _onchange_registration_entity(self):
        if self.role == "doctor" and self.doctor_id.hospital_id:
            self.hospital_id = self.doctor_id.hospital_id
            self.registration_code = self.doctor_id.hospital_id.registration_code
        elif self.role == "lab" and self.lab_id:
            self.hospital_id = self.lab_id.hospital_id
            self.registration_code = self.lab_id.registration_code
        elif self.role == "pharmacy" and self.pharmacy_id:
            self.hospital_id = self.pharmacy_id.hospital_id
            self.registration_code = self.pharmacy_id.registration_code
        elif self.role in ("admin", "reception", "accountant") and self.hospital_id:
            self.registration_code = self.hospital_id.registration_code

    @api.constrains("role", "hospital_id", "doctor_id", "lab_id", "pharmacy_id", "registration_code")
    def _check_role_link(self):
        for profile in self:
            if profile.role == "doctor" and not profile.doctor_id:
                raise ValidationError(_("يجب ربط مستخدم الطبيب بسجل طبيب."))
            if profile.role == "lab" and not profile.lab_id:
                raise ValidationError(_("يجب ربط مستخدم المعمل بسجل معمل."))
            if profile.role == "pharmacy" and not profile.pharmacy_id:
                raise ValidationError(_("يجب ربط مستخدم الصيدلية بسجل صيدلية."))
            if profile.role in ("admin", "reception", "accountant") and not profile.hospital_id:
                raise ValidationError(_("يجب ربط مستخدم الإدارة أو الاستقبال أو الحسابات بمستشفى."))

            entity = False
            if profile.role == "doctor":
                entity = profile.doctor_id.hospital_id
            elif profile.role == "lab":
                entity = profile.lab_id
            elif profile.role == "pharmacy":
                entity = profile.pharmacy_id
            elif profile.role in ("admin", "reception", "accountant"):
                entity = profile.hospital_id

            if not entity or entity.contract_state != "approved":
                raise ValidationError(_("لا يمكن تسجيل المستخدم قبل اعتماد عقد الجهة."))
            if profile.registration_code != entity.registration_code:
                raise ValidationError(_("كود التسجيل غير صحيح أو لا يخص الجهة المحددة."))

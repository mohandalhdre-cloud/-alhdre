from datetime import datetime

from odoo import http, _
from odoo.http import request


class HospitalPatientPortal(http.Controller):

    def _registration_values(self, error=None, submitted=None):
        hospitals = request.env["hospital.organization"].sudo().search(
            [("contract_state", "=", "approved"), ("active", "=", True)],
            order="name",
        )
        doctors = request.env["hospital.doctor"].sudo().search(
            [
                ("active", "=", True),
                ("hospital_id", "in", hospitals.ids),
                ("hospital_id.contract_state", "=", "approved"),
            ],
            order="name",
        )
        specialties = doctors.mapped("specialty_id").sorted(key=lambda specialty: specialty.name or "")
        return {
            "hospitals": hospitals,
            "doctors": doctors,
            "specialties": specialties,
            "error": error,
            "submitted": submitted or {},
        }

    @http.route("/hospital/register", type="http", auth="public", website=True, methods=["GET", "POST"], csrf=True)
    def patient_register(self, **post):
        if request.httprequest.method == "GET":
            return request.render("hospital_management.patient_online_registration", self._registration_values())

        required_fields = ["patient_name", "phone", "age", "gender", "hospital_id", "doctor_id", "appointment_date"]
        if any(not post.get(field_name) for field_name in required_fields):
            values = self._registration_values(_("يرجى تعبئة جميع الحقول المطلوبة."), post)
            return request.render("hospital_management.patient_online_registration", values)

        try:
            hospital_id = int(post["hospital_id"])
            doctor_id = int(post["doctor_id"])
            age = int(post["age"])
            appointment_date = datetime.strptime(post["appointment_date"], "%Y-%m-%dT%H:%M")
        except (TypeError, ValueError):
            values = self._registration_values(_("بيانات الحجز غير صحيحة."), post)
            return request.render("hospital_management.patient_online_registration", values)

        hospital = request.env["hospital.organization"].sudo().search(
            [
                ("id", "=", hospital_id),
                ("contract_state", "=", "approved"),
                ("active", "=", True),
            ],
            limit=1,
        )
        doctor = request.env["hospital.doctor"].sudo().search(
            [
                ("id", "=", doctor_id),
                ("hospital_id", "=", hospital.id),
                ("active", "=", True),
            ],
            limit=1,
        )
        if not hospital or not doctor:
            values = self._registration_values(_("المستشفى أو الطبيب المحدد غير متاح للحجز."), post)
            return request.render("hospital_management.patient_online_registration", values)

        patient_model = request.env["hospital.patient"].sudo()
        normalized_phone = post["phone"].strip()
        patient = patient_model.search(
            [("phone", "=", normalized_phone), ("hospital_id", "=", hospital.id)],
            limit=1,
        )
        patient_values = {
            "name": post["patient_name"].strip(),
            "hospital_id": hospital.id,
            "phone": normalized_phone,
            "age": age,
            "gender": post["gender"],
        }
        if patient:
            patient.write(patient_values)
        else:
            patient = patient_model.create(patient_values)

        appointment = request.env["hospital.appointment"].sudo().create(
            {
                "patient_id": patient.id,
                "doctor_id": doctor.id,
                "appointment_date": appointment_date,
                "payment_method": post.get("payment_method") or "cash",
                "payment_state": "draft",
                "state": "booked",
            }
        )
        return request.render(
            "hospital_management.patient_online_registration_success",
            {"appointment": appointment, "hospital": hospital, "doctor": doctor},
        )

    @http.route("/hospital/track", type="http", auth="public", website=True, methods=["GET", "POST"], csrf=True)
    def patient_track(self, **post):
        appointment = False
        error = False
        if request.httprequest.method == "POST":
            code = (post.get("tracking_code") or "").strip()
            phone = (post.get("phone") or "").strip()
            if code and phone:
                appointment = request.env["hospital.appointment"].sudo().search(
                    [
                        ("name", "=", code),
                        ("name", "!=", "/"),
                        ("payment_state", "=", "paid"),
                        ("patient_id.phone", "=", phone),
                    ],
                    limit=1,
                )
            if not appointment:
                error = _("لم يتم العثور على ملف مطابق لرقم المتابعة ورقم الهاتف.")
        return request.render(
            "hospital_management.patient_tracking_page",
            {"appointment": appointment, "error": error, "submitted": post},
        )

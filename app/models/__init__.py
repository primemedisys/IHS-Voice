# Importing every model here lets Alembic see all tables.
from app.models.call_logs import CallLog
from app.models.call_summary import CallSummary
from app.models.callback import Callback
from app.models.patient import Patient
from app.models.appointment import Appointment
from app.models.campaign import Campaign
from app.models.inbound_inquiry import InboundInquiry
from app.models.caller import Caller
from app.models.call_message import CallMessage
from app.models.bot_config import BotConfig, BotConfigHistory
from app.models.patient_instruction import PatientInstruction
from app.models.instruction_question import InstructionQuestion
from app.models.appointment_attempt import AppointmentAttempt
from app.models.care_episode import CareEpisode
from app.models.surgery_plan import SurgeryPlan
from app.models.patient_booking import PatientBooking, PatientBookingEvent
from app.models.patient_category import PatientCategory, PatientCategoryLink
from app.models.opd_visit import OpdVisit

__all__ = [
    "Patient", 
    "CallLog", 
    "Callback", 
    "CallSummary", 
    "Appointment",
    "Campaign",
    "InboundInquiry", 
    "Caller",
    "CallMessage", 
    "BotConfig", 
    "BotConfigHistory",
    "PatientInstruction", 
    "InstructionQuestion", 
    "AppointmentAttempt",
    "CareEpisode",
    "SurgeryPlan",
    "PatientBooking",
    "PatientBookingEvent",
    "PatientCategory",
    "PatientCategoryLink",
    "OpdVisit",
]

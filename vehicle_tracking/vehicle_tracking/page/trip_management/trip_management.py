import json
import traceback
from datetime import datetime, timedelta

import frappe
import requests
from frappe import _
from frappe.utils import get_datetime, getdate

from vehicle_tracking.vehicle_tracking.apis.get_wialon_data import wialon_login

TRIP_STATUSES = ("Scheduled", "In-Transit", "Completed")
REQUEST_TIMEOUT = 20


@frappe.whitelist()
def update_trip_status(trip_id, status):
    """Move a trip Scheduled -> In-Transit -> Completed (and nothing else)."""
    if status not in ("In-Transit", "Completed"):
        frappe.throw(_("Invalid trip status: {0}").format(status))

    doc = frappe.get_doc("Delivery Trip", trip_id)
    if doc.docstatus != 1:
        frappe.throw(_("Only submitted trips can be started or completed."))

    # Older trips may have an empty status; they are Scheduled.
    current = doc.custom_trip_status or "Scheduled"
    expected = {"In-Transit": "Scheduled", "Completed": "In-Transit"}[status]
    if current != expected:
        frappe.throw(_("Trip {0} is {1}; it cannot be set to {2}.").format(trip_id, current, status))

    if status == "In-Transit":
        busy = frappe.db.exists("Delivery Trip", {
            "vehicle": doc.vehicle,
            "custom_trip_status": "In-Transit",
            "docstatus": 1,
            "name": ["!=", trip_id],
        })
        if busy:
            frappe.throw(_("Vehicle {0} already has a trip in transit ({1}). Complete it first.").format(doc.vehicle, busy))
        values = {"custom_trip_status": status, "custom_start_time": datetime.now()}
    else:
        values = {"custom_trip_status": status, "custom_end_time": datetime.now()}

    frappe.db.set_value("Delivery Trip", trip_id, values)
    frappe.db.commit()
    return {"success": True, "trip_id": trip_id, "trip_status": status}


def format_timedelta(delta):
    """Format timedelta to HH:MM:SS"""
    total_seconds = int(delta.total_seconds())
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def _delivery_times(trip_start, notes):
    """Time taken per delivery: from the trip start (or the previous delivery) to its completion."""
    completed = sorted(
        (n for n in notes if n.get("custom_delivery_complete_time")),
        key=lambda n: get_datetime(n["custom_delivery_complete_time"]),
    )
    times = {}
    prev = get_datetime(trip_start) if trip_start else None
    for n in completed:
        done = get_datetime(n["custom_delivery_complete_time"])
        if prev:
            # Never negative (e.g. a delivery recorded before the trip was started).
            times[n["name"]] = format_timedelta(max(done - prev, timedelta(0)))
        prev = done
    return times


@frappe.whitelist()
def calculate_delivery_time(trip_id, delivery_id=None):
    """
    Calculate time taken for deliveries in a trip.
    - If delivery_id is provided -> return only that delivery's time.
    - Otherwise -> return dict for all deliveries in the trip.
    """
    try:
        trip_start = frappe.db.get_value("Delivery Trip", trip_id, "custom_start_time")
        delivery_ids = frappe.get_all(
            "Delivery Stop",
            filters={"parent": trip_id, "parentfield": "delivery_stops"},
            pluck="delivery_note",
            limit_page_length=0,
        )
        notes = frappe.get_all(
            "Delivery Note",
            filters={"name": ["in", [d for d in delivery_ids if d]]},
            fields=["name", "custom_delivery_complete_time"],
            limit_page_length=0,
        )
        times = _delivery_times(trip_start, notes)
        if delivery_id:
            return times.get(delivery_id, "00:00:00")
        return times

    except Exception as e:
        frappe.log_error(frappe.get_traceback(), f"Error in calculating delivery time: {e}")
        return "00:00:00" if delivery_id else {}


@frappe.whitelist()
def mark_delivery_completed(delivery_id):
    """Mark a delivery note as completed and return the time taken."""
    try:
        doc = frappe.get_doc("Delivery Note", delivery_id)
        if doc.docstatus != 1:
            frappe.throw(_("Delivery Note {0} must be submitted first.").format(delivery_id))

        trip_id = frappe.db.get_value("Delivery Stop", {"delivery_note": delivery_id, "parenttype": "Delivery Trip"}, "parent")
        if not trip_id:
            frappe.throw(_("Delivery Note {0} is not on any Delivery Trip.").format(delivery_id))

        if (frappe.db.get_value("Delivery Trip", trip_id, "custom_trip_status") or "Scheduled") != "In-Transit":
            frappe.throw(_("Trip {0} is not in transit. Start the trip first.").format(trip_id))

        # Completing twice must not overwrite the original completion time.
        if doc.custom_delivery_status != "Completed":
            latitude, longitude = get_live_position(doc.custom_vehicle_assigned) if doc.custom_vehicle_assigned else (None, None)

            frappe.db.set_value("Delivery Note", delivery_id, {
                "custom_delivery_status": "Completed",
                "custom_delivery_complete_time": datetime.now(),
                "custom_latitude": latitude,
                "custom_longitude": longitude,
            })
            frappe.db.commit()
            send_delivery_completed_email(delivery_id, trip_id)

        return {
            "success": True,
            "delivery_id": delivery_id,
            "time_taken": calculate_delivery_time(trip_id, delivery_id),
        }

    except frappe.ValidationError:
        raise
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), f"mark_delivery_completed error: {e}")
        frappe.throw(_("Could not complete delivery {0}. Please try again.").format(delivery_id))


#######################################################################
# bench execute vehicle_tracking.vehicle_tracking.page.trip_management.trip_management.get_trips_by_vehicle --kwargs "{'vehicle_name':'All','trip_status':'Scheduled'}"
######################################################################

def _scheduled_date_field():
    """Scheduled trips have no start time yet, so filter them by planned departure."""
    return "departure_time" if frappe.get_meta("Delivery Trip").has_field("departure_time") else "creation"


@frappe.whitelist()
def get_trips_by_vehicle(vehicle_name, trip_status, trip_date=None):
    """Trips with their delivery notes, completed deliveries and time taken."""
    if trip_status not in TRIP_STATUSES:
        frappe.throw(_("Invalid trip status: {0}").format(trip_status))

    try:
        filters = {"docstatus": 1}
        or_filters = None
        date_field = "custom_start_time"

        if vehicle_name and vehicle_name != "All":
            filters["vehicle"] = vehicle_name

        if trip_status == "Scheduled":
            # Trips saved before a status default existed have an empty status.
            or_filters = [["custom_trip_status", "=", "Scheduled"], ["custom_trip_status", "is", "not set"]]
            date_field = _scheduled_date_field()
        else:
            filters["custom_trip_status"] = trip_status

        if trip_date:
            day = getdate(trip_date).strftime("%Y-%m-%d")
            filters[date_field] = ["between", [f"{day} 00:00:00", f"{day} 23:59:59"]]

        fields = ["name", "custom_trip_status", "vehicle", "custom_start_time", "custom_end_time"]
        if date_field not in fields:
            fields.append(date_field)

        trips = frappe.get_all(
            "Delivery Trip", filters=filters, or_filters=or_filters,
            fields=fields, order_by="creation desc", limit_page_length=0,
        )

        # Which vehicles already have a trip in transit (they cannot start another).
        running = {}
        for t in frappe.get_all("Delivery Trip", filters={"custom_trip_status": "In-Transit", "docstatus": 1},
                                fields=["vehicle"], limit_page_length=0):
            if t.get("vehicle"):
                running[t["vehicle"]] = True

        result = {}
        if trips:
            # Three queries for the whole list instead of several per trip.
            stops = frappe.get_all(
                "Delivery Stop",
                filters={"parent": ["in", [t["name"] for t in trips]], "parentfield": "delivery_stops"},
                fields=["parent", "delivery_note"],
                order_by="idx asc",
                parent_doctype="Delivery Trip",
                limit_page_length=0,
            )
            stops_by_trip = {}
            for s in stops:
                if s.get("delivery_note"):
                    stops_by_trip.setdefault(s["parent"], []).append(s["delivery_note"])

            all_ids = list({d for ids in stops_by_trip.values() for d in ids})
            notes = {}
            if all_ids:
                notes = {
                    n["name"]: n
                    for n in frappe.get_all(
                        "Delivery Note",
                        filters={"name": ["in", all_ids]},
                        fields=["name", "custom_delivery_status", "custom_location", "custom_delivery_complete_time"],
                        limit_page_length=0,
                    )
                }

            for trip in trips:
                vehicle = trip.get("vehicle")
                if not vehicle:
                    continue
                running.setdefault(vehicle, False)

                ids = stops_by_trip.get(trip["name"], [])
                trip_notes = [notes[i] for i in ids if i in notes]
                shown = trip.get("custom_start_time") or (trip.get(date_field) if date_field != "custom_start_time" else None)

                result.setdefault(vehicle, []).append({
                    "trip_id": trip["name"],
                    "delivery_id": ids,
                    "delivery_locations": {n["name"]: n.get("custom_location") for n in trip_notes},
                    "completed_delivery_ids": [n["name"] for n in trip_notes if n.get("custom_delivery_status") == "Completed"],
                    "delivery_times": _delivery_times(trip.get("custom_start_time"), trip_notes),
                    "status": trip.get("custom_trip_status") or "Scheduled",
                    "date": get_datetime(shown).date() if shown else None,
                })

        return {"trips": result, "running": running}

    except Exception as e:
        # Surface the failure: an empty result is indistinguishable from "no trips".
        frappe.log_error(frappe.get_traceback(), f"Error in get_trips_by_vehicle: {e}")
        frappe.throw(_("Could not load trips. Please try again."))


@frappe.whitelist()
def store_incomplete_delivery_reason(trip_id, pending_deliveries, reason):
    """Close a trip that still has undelivered stops, recording why."""
    try:
        reason = (reason or "").strip()
        if not reason:
            frappe.throw(_("Please give a reason."))

        if (frappe.db.get_value("Delivery Trip", trip_id, "custom_trip_status") or "Scheduled") != "In-Transit":
            frappe.throw(_("Trip {0} is not in transit.").format(trip_id))

        pending = frappe.parse_json(pending_deliveries) or []
        now = datetime.now()

        for dn in pending:
            frappe.db.set_value("Delivery Note", dn, {"custom_reason": reason, "custom_update_datetime": now})

        frappe.db.set_value("Delivery Trip", trip_id, {
            "custom_reason": reason,
            "custom_update_datetime": now,
            "custom_end_time": now,
            "custom_trip_status": "Completed",
        })
        frappe.db.commit()
        return {"success": True}

    except frappe.ValidationError:
        raise
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), f"Error in store incomplete delivery reason: {e}")
        frappe.throw(_("Could not close trip {0}. Please try again.").format(trip_id))


def get_live_position(vehicle_name):
    """Latest (latitude, longitude) of a vehicle from Wialon, or (None, None)."""
    latitude, longitude = None, None
    try:
        settings = frappe.get_single("Vehicle Tracking Settings")
        base_url = settings.wialon_base_url
        vehicle_id = frappe.db.get_value("Vehicle", vehicle_name, "custom_vehicle_id")

        params = {
            "itemId": vehicle_id,
            "lastTime": 0,
            "lastCount": 1,
            "flags": 1,
            "flagsMask": 65281,
            "loadCount": 1,
        }

        def fetch(sid):
            url = f"{base_url}?svc=messages/load_last&params={frappe.as_json(params)}&sid={sid}"
            return requests.post(url, timeout=REQUEST_TIMEOUT).json()

        pos = fetch(settings.wialon_session_id)
        if isinstance(pos, dict) and pos.get("error") == 1:  # session expired
            wialon_login()
            pos = fetch(frappe.get_single("Vehicle Tracking Settings").wialon_session_id)

        messages = pos.get("messages") if isinstance(pos, dict) else None
        if messages and "pos" in messages[0]:
            latitude = messages[0]["pos"]["y"]
            longitude = messages[0]["pos"]["x"]

    except Exception as e:
        frappe.log_error(traceback.format_exc(), f"Error in get live position function: {e}")

    return latitude, longitude


def send_delivery_completed_email(delivery_id,trip_id):
    try:
        doc = frappe.get_doc("Delivery Note",delivery_id)

        subject = f"Delivery {delivery_id} Completed"

        message = f"""
        Delivery ID: {delivery_id} <br>
        Vehicle: {doc.custom_vehicle_assigned} <br>
        Trip ID: {trip_id} <br>
        Completed Time: {doc.custom_delivery_complete_time} <br>
        """
        # recipients can be static or fetched dynamically
        # recipients = ["kimi@sanskartechnolab.com"]
        recipients = ["kimi@sanskartechnolab.com","s.darji@apex-steel.com"]

        frappe.sendmail(
            recipients=recipients,
            subject=subject,
            message=message
        )
        
        # logger.info("EMAIL Sent Successfully for Delivery Complete !!!")
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "Delivery Email Failed")

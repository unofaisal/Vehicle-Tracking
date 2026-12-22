from datetime import datetime, timezone
import frappe
import requests
from vehicle_tracking.vehicle_tracking.apis.common_utils import login, update_session_id


# Function for fetching the resources details and resource report template details and update it in the doctype
@frappe.whitelist()
def get_resource_details():
    try:

        sid,gis_id = login()
        params = {
            "spec": {
                "itemsType": "avl_resource",
                "propName": "sys_name",
                "propValueMask": "*",
                "sortType": "sys_name"
            },
            "force": 1,
            "flags": 8913,
            "from": 0,
            "to": 0
        }
        url = f"https://hst-api.wialon.com/wialon/ajax.html?svc=core/search_items&params={frappe.as_json(params)}&sid={sid}"
        res = requests.post(url)
        data = res.json().get("items",[])

        for d in data:
            doc = frappe.get_doc("Resources",d["nm"])
            if "rep" in d:
                for k,v in d["rep"].items():
                    child_row = doc.append("templates", {})  # child table fieldname
                    child_row.template_id = v["id"]
                    child_row.template_name = v["n"]
                    doc.save()
    
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), f"Error in get resource details Function, {e}")


@frappe.whitelist()
def get_template_name(resource):
    doc = frappe.get_doc("Resources", resource)
    return [row.template_name for row in doc.templates]

def _to_epoch(value):
    """The page sends exact Unix seconds; accept ISO strings (read as UTC) for older callers."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp())


def _exec_report(sid, params):
    url = f"https://hst-api.wialon.com/wialon/ajax.html?svc=report/exec_report&params={frappe.as_json(params)}&sid={sid}"
    return requests.post(url, timeout=60).json()


@frappe.whitelist()
def get_report_result(resource, template, unit, start, end):
    try:
        start_time = _to_epoch(start)
        end_time = _to_epoch(end)
        if start_time >= end_time:
            frappe.throw("The start time must be before the end time.")

        doc = frappe.get_doc("Sessions Management", "Report Execution")
        sid = doc.session_id

        if sid is None:
            sid, gis_id = login()
            update_session_id("Report Execution", sid, gis_id)

        params = {
            "reportResourceId": frappe.db.get_value("Resources", resource, "resource_id"),
            "reportTemplateId": frappe.db.get_value("Resource Report Template", {"parent": resource, "template_name": template}, "template_id"),
            "reportTemplate": None,
            "reportObjectId": frappe.db.get_value("Vehicle", unit, "custom_vehicle_id"),
            "reportObjectSecId": 0,
            "interval": {"from": start_time, "to": end_time, "flags": 0},
        }

        data = _exec_report(sid, params)

        if isinstance(data, dict) and data.get("error") == 1:  # session expired
            sid, gis_id = login()
            update_session_id("Report Execution", sid, gis_id)
            data = _exec_report(sid, params)

        if not isinstance(data, dict) or "reportResult" not in data:
            frappe.throw("Wialon could not run this report. Check the resource, template and unit.")

        tables = data["reportResult"]["tables"]

        final_result = {
            t["label"]: {"colums": t["header"], "rows": [], "total_rows": t["rows"], "table_index": index}
            for index, t in enumerate(tables)
        }
        return get_result_rows(sid, final_result)

    except frappe.ValidationError:
        raise
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), f"Error in get report result Function, {e}")
        frappe.throw("Could not run the report. Please try again.")


@frappe.whitelist()
def clean_up_result():
    doc = frappe.get_doc("Sessions Management","Report Execution")
    sid = doc.session_id

    try:
        url = f"https://hst-api.wialon.com/wialon/ajax.html?svc=report/cleanup_result&params={{}}&sid={sid}"
        res = requests.post(url)
        data = res.json()
        # if "error" in data and data["error"] == 0:
        #     frappe.log_error("Report Cleared successfully")
        return data
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), f"Error in get clean up result Function, {e}")


def get_result_rows(sid,result):

    try:
        for k,v in result.items():

            params = {
                "tableIndex": v['table_index'],
                "indexFrom": 0,
                "indexTo": v['total_rows']
            }

            url = f"https://hst-api.wialon.com/wialon/ajax.html?svc=report/get_result_rows&params={frappe.as_json(params)}&sid={sid}"
            res = requests.post(url)
            data = res.json()

            for i in data:
                if "c" not in i:
                    continue
                # List comprehension version of your loop
                row = [item.get("t") if isinstance(item, dict) else item for item in i["c"]]
                v.setdefault('rows', []).append(row)

        return result

    except Exception as e:
        frappe.log_error(frappe.get_traceback(), f"Error in get result row Function, {e}")
"""Read both retained legacy totals and the current unlabelled ending rows."""

from io import BytesIO
from openpyxl import Workbook
from backend.app.estimation.summary import extract_estimation_summary


def extract(workbook):
    output = BytesIO()
    workbook.save(output)
    return extract_estimation_summary(output.getvalue())


def main():
    for compact in (False, True):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Ground Floor" if compact else "Abstract"
        if compact:
            sheet["A8"] = "Name of the Work : Proposed construction of a house at Adoni"
            sheet["I14"] = "Estimated Cost (Rs.)"
            sheet["L14"] = 2744000
            sheet["A20"] = "(Rupees Twenty Seven Lakh Forty Four Thousand only)"
        sheet["A24"] = "A B S T R A C T" if compact else "Description of Component / Work"
        sheet["B25"] = "Cost of construction of Ground Floor"
        sheet["L25"] = 2744000
        sheet["B26"] = "Custom utility"
        sheet["L26"] = 3000
        sheet["L28"] = 2747000
        sheet["A29"] = "(Rupees Twenty Seven Lakh Forty Seven Thousand only)"
        sheet["L29"] = 2747000
        current = extract(workbook)
        assert [item["label"] for item in current["components"]] == ["Ground Floor", "Custom utility"]
        assert current["totalEstimatedCost"] == 2747000
        # Retained older exports still use the labelled aggregate row.
        sheet["A28"] = "TOTAL ESTIMATED PROJECT COST"
        assert extract(workbook) == current
        workbook.close()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Abstract"
    sheet["A15"] = "Description of Component / Work"
    sheet["B16"] = "Cost of construction of Ground Floor"
    sheet["L16"] = 5000
    sheet["B17"] = "Cost of construction of First Floor"
    sheet["A18"] = "COMMON EXTERNAL WORKS AND PROJECT CHARGES"
    sheet["B19"] = "Water Supply and Sanitary Works"
    sheet["B20"] = "Electrical Works"
    sheet["L20"] = 0
    sheet["B21"] = "Boundary Wall and Gates"
    sheet["L21"] = 1000
    sheet["B22"] = "Custom work with no amount entered"
    sheet["L23"] = 6000
    sheet["A24"] = "(Rupees Six Thousand only)"
    sheet["L24"] = 6000
    result = extract(workbook)
    assert [(item["label"], item["estimatedCost"]) for item in result["components"]] == [
        ("Ground Floor", 5000), ("First Floor", None), ("Electrical Works", 0),
        ("Boundary Wall and Gates", 1000), ("Custom work with no amount entered", None),
    ]
    assert result["totalEstimatedCost"] == 6000
    workbook.close()
    print("PASS: current and retained Abstract extraction, with unused stock rows excluded")


if __name__ == "__main__":
    main()

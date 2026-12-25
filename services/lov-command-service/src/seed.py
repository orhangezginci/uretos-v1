"""
Default list values delivered with the platform. (group_id, sort_order, en, de)

A group_id is stored with crew members: never change or reuse one.
"""

CREW_ROLES = [
    (101, 10, "Material Handler", "Materialversorger"),
    (102, 20, "Line Operator", "Maschinenbediener"),
    (103, 30, "Setup Technician", "Einrichter"),
    (104, 40, "Quality Inspector", "Qualitätsprüfer"),
    (105, 50, "Quality Engineer", "Qualitätsingenieur"),
    (106, 60, "CNC Machinist", "CNC-Zerspaner"),
    (107, 70, "CNC Specialist", "CNC-Spezialist"),
    (108, 80, "5-Axis Lead", "Leitung 5-Achs-Bearbeitung"),
    (109, 90, "Lead Mfg. Engineer", "Leitender Fertigungsingenieur"),
    (110, 100, "Assembler", "Monteur"),
    (111, 110, "Automation Tech", "Automatisierungstechniker"),
    (112, 120, "Maintenance Tech", "Instandhaltungstechniker"),
    (113, 130, "OPC UA Lead", "OPC-UA-Verantwortlicher"),
    (114, 140, "OPC UA Trainee", "OPC-UA-Nachwuchskraft"),
    (115, 150, "LOTO Master", "LOTO-Verantwortlicher"),
    (116, 160, "Robotics Trainee", "Nachwuchskraft Robotik"),
    (117, 170, "Tooling Trainee", "Nachwuchskraft Werkzeugbau"),
    (118, 180, "Multi-Cell Float", "Zellenspringer"),
    (119, 190, "Shift Relief", "Schichtablösung"),
    (120, 200, "Junior Relief", "Junior-Ablösung"),
    (121, 210, "QA Float", "QS-Springer"),
    (122, 220, "Trainee", "Auszubildender"),
]


def default_rows():
    for group_id, sort_order, en, de in CREW_ROLES:
        for language_code, value in (("en", en), ("de", de)):
            yield {
                "lov_type": "crew_role",
                "group_id": group_id,
                "sort_order": sort_order,
                "language_code": language_code,
                "value": value,
            }

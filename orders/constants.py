"""Indian states and union territories for addresses (checkout now, saved addresses in Phase 6).

Codes are the ISO 3166-2:IN subdivision codes without the "IN-" prefix, as current in 2026
(CG, OD, TS, UK and DH replaced CT, OR, TG, UT and DN/DD): https://en.wikipedia.org/wiki/ISO_3166-2:IN
Order.state stores the code; get_state_display() gives the name.
"""

STATES = [
    ("AP", "Andhra Pradesh"),
    ("AR", "Arunachal Pradesh"),
    ("AS", "Assam"),
    ("BR", "Bihar"),
    ("CG", "Chhattisgarh"),
    ("GA", "Goa"),
    ("GJ", "Gujarat"),
    ("HR", "Haryana"),
    ("HP", "Himachal Pradesh"),
    ("JH", "Jharkhand"),
    ("KA", "Karnataka"),
    ("KL", "Kerala"),
    ("MP", "Madhya Pradesh"),
    ("MH", "Maharashtra"),
    ("MN", "Manipur"),
    ("ML", "Meghalaya"),
    ("MZ", "Mizoram"),
    ("NL", "Nagaland"),
    ("OD", "Odisha"),
    ("PB", "Punjab"),
    ("RJ", "Rajasthan"),
    ("SK", "Sikkim"),
    ("TN", "Tamil Nadu"),
    ("TS", "Telangana"),
    ("TR", "Tripura"),
    ("UP", "Uttar Pradesh"),
    ("UK", "Uttarakhand"),
    ("WB", "West Bengal"),
]

UNION_TERRITORIES = [
    ("AN", "Andaman and Nicobar Islands"),
    ("CH", "Chandigarh"),
    ("DH", "Dadra and Nagar Haveli and Daman and Diu"),
    ("DL", "Delhi"),
    ("JK", "Jammu and Kashmir"),
    ("LA", "Ladakh"),
    ("LD", "Lakshadweep"),
    ("PY", "Puducherry"),
]

# One alphabetical list, the way customers look for their state in a drop-down.
INDIAN_STATES = sorted(STATES + UNION_TERRITORIES, key=lambda choice: choice[1])
STATE_NAMES = dict(INDIAN_STATES)

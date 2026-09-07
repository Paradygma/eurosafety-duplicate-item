"""Generic Notion property -> plain text/value extraction."""


def _rich_text_to_plain(rich_text_list):
    return "".join(rt.get("plain_text", "") for rt in rich_text_list or [])


def property_value(prop):
    """Return the raw python value of a Notion property (str/float/None)."""
    if prop is None:
        return None
    ptype = prop.get("type")
    if ptype == "title":
        return _rich_text_to_plain(prop.get("title"))
    if ptype == "rich_text":
        return _rich_text_to_plain(prop.get("rich_text"))
    if ptype == "text":
        return _rich_text_to_plain(prop.get("text"))
    if ptype == "number":
        return prop.get("number")
    if ptype == "select":
        sel = prop.get("select")
        return sel.get("name") if sel else ""
    if ptype == "status":
        st = prop.get("status")
        return st.get("name") if st else ""
    if ptype == "date":
        d = prop.get("date")
        return d.get("start") if d else None
    if ptype == "url":
        return prop.get("url")
    if ptype == "formula":
        formula = prop.get("formula") or {}
        ftype = formula.get("type")
        if ftype == "string":
            return formula.get("string")
        if ftype == "number":
            return formula.get("number")
        if ftype == "boolean":
            return formula.get("boolean")
        if ftype == "date":
            d = formula.get("date")
            return d.get("start") if d else None
        return None
    raise ValueError(f"Unsupported Notion property type: {ptype}")


def created_by_value(prop):
    """Return (name, email) for a 'created_by' property. email è None se
    l'integrazione Notion non ha la capability 'Read user email addresses'
    abilitata (senza quella, l'API omette il campo person.email)."""
    if prop is None or prop.get("type") != "created_by":
        return None, None
    user = prop.get("created_by") or {}
    name = user.get("name")
    email = (user.get("person") or {}).get("email")
    return name, email

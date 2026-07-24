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
    raise ValueError(f"Unsupported Notion property type: {ptype}")

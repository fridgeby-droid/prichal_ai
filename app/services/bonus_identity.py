"""SQL expressions for retail_sales s and its bonus_observations b row.

Legacy rows carry only the whole source JSON digest, so never rebind a
mismatched legacy response without rereading it. New rows track sale identity
and financial fields independently of incidental Saby payload changes.
"""

SALE_SIGNATURE = """('v2:' || md5(jsonb_build_array(
    s.point_id, s.sale_id, lower(s.sale_key), s.customer_id,
    s.total_price, s.total_discount, s.is_return, s.deleted
)::text))"""

BONUS_CURRENT = f"""(CASE WHEN left(b.fingerprint,3)='v2:'
    THEN b.fingerprint={SALE_SIGNATURE}
    ELSE b.fingerprint=md5(s.raw_json::text) END)"""

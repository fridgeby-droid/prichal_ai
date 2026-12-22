-- Предпросмотр для Core 1.7.36. Выполнить в prichal_core.
-- Только SELECT. Не обращается к Saby, не создаёт документов.
-- Автовыбор: последняя принятая заявка, в которой есть хотя бы два
-- различных товара одного прайса с подтверждённой единицей и шагом.
-- Возвращаются только две позиции для сверки, не полная заявка!
-- Для конкретной заявки замените NULL в следующей строке на её номер (ID).
WITH settings AS (SELECT CAST(NULL AS INTEGER) AS order_id),
items AS (
 SELECT o.id AS order_id, o.accepted_at, s.id AS store_id, s.name AS store_name,
        v.name AS supplier, l.id AS list_key, l.connection AS source_connection,
        l.point_id, l.external_id AS price_list_id, i.external_id AS source_item_id,
        p.id AS core_product_id, COALESCE(i.source_name,p.name) AS product,
        i.source_unit AS unit, SUM(t.quantity) AS quantity, i.step
 FROM orders o
 JOIN stores s ON s.id=o.store_id AND s.active
 JOIN suppliers v ON v.id=o.supplier_id AND v.active
 JOIN order_items t ON t.order_id=o.id
 JOIN products p ON p.id=t.product_id AND p.active AND p.supplier_id=v.id
 JOIN imported_price_items i ON i.product_id=p.id AND i.present
 JOIN imported_price_lists l ON l.id=i.price_list_id AND l.supplier_id=v.id
 CROSS JOIN settings cfg
 WHERE o.status='accepted' AND o.accepted_at IS NOT NULL
   AND (cfg.order_id IS NULL OR cfg.order_id=o.id)
   AND TRIM(i.external_id)<>'' AND TRIM(i.source_unit)<>''
   AND t.snapshot_unit=i.source_unit AND p.unit=i.source_unit
   AND i.confirmed_unit=i.source_unit AND i.step>0
 GROUP BY o.id,o.accepted_at,s.id,s.name,v.name,l.id,l.connection,l.point_id,
          l.external_id,i.external_id,p.id,i.source_name,p.name,i.source_unit,i.step
 HAVING MIN(t.quantity)>0 AND MIN(CASE WHEN MOD(t.quantity,NULLIF(i.step,0))=0 THEN 1 ELSE 0 END)=1
), sample AS (
 SELECT order_id,list_key,accepted_at FROM items
 GROUP BY order_id,list_key,accepted_at HAVING COUNT(DISTINCT source_item_id)>=2
 ORDER BY accepted_at DESC,order_id DESC,list_key LIMIT 1
)
SELECT i.order_id,i.store_id,i.store_name,i.supplier,i.source_connection,
       i.point_id,i.price_list_id,i.core_product_id,i.source_item_id,i.product,i.quantity,i.unit
FROM items i JOIN sample a ON a.order_id=i.order_id AND a.list_key=i.list_key
ORDER BY i.core_product_id LIMIT 2;
-- store_id — ID магазина Core, НЕ склада Saby. point_id — точка прайса.
-- source_item_id требует сверки с идентификатором складской карточки.
-- Пустой результат: нет подходящей пары; не отправляйте частичный документ.

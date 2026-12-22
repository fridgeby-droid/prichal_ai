import asyncio
import pytest
from scripts import warehouse_probe as w


@pytest.fixture(autouse=True)
def instant(monkeypatch):
    async def skip(seconds):
        pass
    monkeypatch.setattr(w.asyncio,"sleep",skip)


@pytest.mark.parametrize("case",["ok","ambiguous","partial","wrong","missing","repeated"])
def test_transfer(monkeypatch,case):
    calls=[]
    row={"Тип":"ВнутрПрм","Дата":"01.12.2026","Номер":"Т-5","Идентификатор":"a"}
    async def request(path,params,method):
        calls.append(method)
        assert path is None
        if method=="СБИС.СписокДокументов":
            f=params["Фильтр"]
            assert f["Тип"]=="ВнутрПрм" and f["ДатаС"]==f["ДатаПо"]==row["Дата"]
            second=f["Навигация"]["Страница"]=="1"
            other=dict(row,Идентификатор="b",Номер="Т-51" if case!="ambiguous" else "Т-5")
            return {"Документ":[row if not second or case=="repeated" else other] if case!="missing" else [],
                    "Навигация":{"ЕстьЕще":"Нет" if second or case=="missing" else "Да"}}
        assert method=="СБИС.ПрочитатьДокумент" and params=={"Документ":{"Идентификатор":"a"}}
        return dict(row,Тип="other" if case=="wrong" else row["Тип"],
                    ЧастичныеДанные="Да" if case=="partial" else "Нет",
                    Вложение=[{"Тип":"TORG","Ссылка":"private"}],Комментарий="private")
    monkeypatch.setattr(w.src,"request",request)
    if case=="ok":
        result=asyncio.run(w.transfer("2026-12-01","Т-5"))
        assert result["attachment_types"]==["TORG"] and "private" not in str(result)
        assert result["assembly_possible"] is None
    else:
        with pytest.raises(w.Invalid):
            asyncio.run(w.transfer("2026-12-01","Т-5"))
        if case in ("ambiguous","missing","repeated"):
            assert "СБИС.ПрочитатьДокумент" not in calls


@pytest.mark.parametrize("case",["ok","mixed","qty","unit","duplicate","same","partial","stock","unknown"])
def test_preview(tmp_path,case,monkeypatch):
    f=tmp_path/"pair.csv"
    a="1,2,Магазин,ai,23109,66,100,0.500000,кг"
    b="1,2,Магазин,ai,23109,66,101,6,шт"
    if case=="mixed": b="3"+b[1:]
    if case=="qty": b=b.replace(",6,",",0,")
    if case=="duplicate": b=b.replace("101","100")
    f.write_text("order_id,store_id,store_name,source_connection,point_id,price_list_id,source_item_id,quantity,unit\n"+a+"\n"+b,encoding="utf-8-sig")
    async def request(path,params):
        assert path=="/retail/company/warehouses" and params=={"companyId":9}
        return [{"id":3},{"id":4}]
    async def price(point,price):
        assert (point,price)==("23109","66")
        return {"complete_snapshot":case!="partial","price_list":{"id":price,"point_id":point},
                "products":[{"id":"100","name":"А","unit":"г" if case=="unit" else "кг"},
                            {"id":"101","name":"Б","unit":"шт"}],"product_count":2}
    async def stock(company,warehouse,products):
        assert company=="9" and warehouse=="3" and products==["100","101"]
        return {"company_id":company,"warehouse_id":warehouse,"complete_requested_scope":True,
                "balances":{"100":"0"} if case=="stock" else {"100":"0","101":"4"}}
    monkeypatch.setattr(w.src,"request",request)
    monkeypatch.setattr(w.prices,"get_price",price)
    monkeypatch.setattr(w.src,"fetch_balances",stock)
    task=w.preview(f,9,3,{"same":3,"unknown":8}.get(case,4))
    if case=="ok":
        result=asyncio.run(task)
        assert result["items"]["100"]["quantity"]=="0.500000"
        assert not result["store_mapping_confirmed"] and result["preview_only"]
    else:
        with pytest.raises(w.Invalid):
            asyncio.run(task)


def test_direct_document_only_summary(monkeypatch):
    async def request(path,params,method):
        assert method=="СБИС.ПрочитатьДокумент"
        return {"Идентификатор":"a","Тип":"TEST","Расширение":{"Проведен":"Нет"},
                "ВложениеУчета":[{"Тип":"xml","Файл":{"Ссылка":"private"}}],
                "ДокументСледствие":[{"Документ":{"Тип":"Example","Номер":"private"}}]}
    monkeypatch.setattr(w.src,"request",request)
    report=asyncio.run(w.read_doc("a"))
    assert report["source_posted_flag"]=="Нет" and report["child_types"]==["Example"]
    assert report["accounting_types"]==["xml"] and "private" not in str(report)

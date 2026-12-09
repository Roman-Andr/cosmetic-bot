import { useEffect } from "react";

import { usePurchasesQuery } from "../../../entities/loyalty/api/queries";
import type { CashbackSource } from "../../../entities/loyalty/model/types";
import { errorMessage, formatDate } from "../../../shared/lib/format";
import type { NoticeHandler } from "../../../shared/model/notice";
import { Icon } from "../../../shared/ui/Icon";
import { Modal } from "../../../shared/ui/Modal";
import { Money } from "../../../shared/ui/Money";
import { ui } from "../../../shared/ui/classes";

const cashbackSourceLabels: Record<CashbackSource, string> = {
  tier: "Уровень",
  birthday: "День рождения",
  promotion: "Акция",
};

export function PurchaseHistoryModal({ onClose, onNotice }: { onClose: () => void; onNotice: NoticeHandler }) {
  const purchasesQuery = usePurchasesQuery();
  const purchases = purchasesQuery.data;
  useEffect(() => {
    if (purchasesQuery.error) onNotice(errorMessage(purchasesQuery.error));
  }, [onNotice, purchasesQuery.error]);
  return <Modal title="Ваши покупки" eyebrow="ИСТОРИЯ" onClose={onClose}>
    {purchasesQuery.isPending ? <div className={ui("modal-loader")}><span className={ui("loader")} />Загружаем покупки…</div> : !purchases ? <div className={ui("empty-state", "compact-empty")}><span><Icon name="bag" /></span><h3>История недоступна</h3><p>Закройте окно и попробуйте ещё раз.</p></div> : purchases.items.length === 0 ? <div className={ui("empty-state", "compact-empty")}><span><Icon name="bag" /></span><h3>Покупок пока нет</h3><p>После первой покупки здесь появятся начисленные бонусы.</p></div> : <ul className={ui("purchase-timeline")}>{purchases.items.map((purchase) => <li key={purchase.id}><span className={ui("purchase-dot")} /><div><small>{formatDate(purchase.created_at)}</small><strong><Money value={purchase.total_amount} /></strong><em>{`${cashbackSourceLabels[purchase.cashback_source]} · ${purchase.cashback_percent}%`}</em></div><b><Money prefix="+" value={purchase.cashback_accrued} /></b></li>)}</ul>}
  </Modal>;
}

"""
Copyright BOOSTRY Co., Ltd.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.

You may obtain a copy of the License at
http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

See the License for the specific language governing permissions and
limitations under the License.

SPDX-License-Identifier: Apache-2.0
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Nullable, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.model.db import BulkTransfer, IDXPersonalInfo, TokenType
from app.model.schema.base import SortOrder, ValueOperator
from app.model.schema.bulk_transfer import (
    ListBulkTransferQuery,
    ListBulkTransferSortItem,
)


@dataclass
class BulkTransferRecordPage:
    total: int
    count: int
    records: list[dict[str, Any]]


async def query_bulk_transfer_records(
    db: AsyncSession,
    upload_id: str,
    token_type: TokenType,
    query: ListBulkTransferQuery,
    issuer_address: str | None,
) -> BulkTransferRecordPage:
    scope = [
        BulkTransfer.upload_id == upload_id,
        BulkTransfer.token_type == token_type,
    ]
    if issuer_address is not None:
        scope.append(BulkTransfer.issuer_address == issuer_address)

    total = await db.scalar(
        select(func.count()).select_from(BulkTransfer).where(*scope)
    )
    if not total:
        return BulkTransferRecordPage(total=0, count=0, records=[])

    from_personal_info = aliased(IDXPersonalInfo)
    to_personal_info = aliased(IDXPersonalInfo)
    from_name = from_personal_info._personal_info["name"].as_string()  # type: ignore[reportPrivateUsage]
    to_name = to_personal_info._personal_info["name"].as_string()  # type: ignore[reportPrivateUsage]

    stmt = (
        select(BulkTransfer, Nullable(from_personal_info), Nullable(to_personal_info))
        .select_from(BulkTransfer)
        .outerjoin(
            from_personal_info,
            and_(
                BulkTransfer.issuer_address == from_personal_info.issuer_address,
                BulkTransfer.from_address == from_personal_info.account_address,
            ),
        )
        .outerjoin(
            to_personal_info,
            and_(
                BulkTransfer.issuer_address == to_personal_info.issuer_address,
                BulkTransfer.to_address == to_personal_info.account_address,
            ),
        )
        .where(*scope)
    )

    filters = []
    if query.from_address_name:
        filters.append(from_name.contains(query.from_address_name, autoescape=True))
    if query.to_address_name:
        filters.append(to_name.contains(query.to_address_name, autoescape=True))
    if query.from_address is not None:
        filters.append(BulkTransfer.from_address == query.from_address)
    if query.to_address is not None:
        filters.append(BulkTransfer.to_address == query.to_address)
    if query.amount is not None:
        match query.amount_operator:
            case ValueOperator.EQUAL:
                filters.append(BulkTransfer.amount == query.amount)
            case ValueOperator.GTE:
                filters.append(BulkTransfer.amount >= query.amount)
            case ValueOperator.LTE:
                filters.append(BulkTransfer.amount <= query.amount)
    if query.status is not None:
        filters.append(BulkTransfer.status == query.status)

    count = total
    if filters:
        stmt = stmt.where(*filters)
        count = await db.scalar(stmt.with_only_columns(func.count())) or 0

    if query.sort_item is not None:
        sort_column = {
            ListBulkTransferSortItem.FROM_ADDRESS_NAME: from_name,
            ListBulkTransferSortItem.TO_ADDRESS_NAME: to_name,
            ListBulkTransferSortItem.AMOUNT: BulkTransfer.amount,
            ListBulkTransferSortItem.STATUS: BulkTransfer.status,
        }[query.sort_item]
        order = (
            sort_column.asc()
            if query.sort_order == SortOrder.ASC
            else sort_column.desc()
        )
        stmt = stmt.order_by(order.nulls_last())
    elif issuer_address is None:
        stmt = stmt.order_by(BulkTransfer.issuer_address)

    stmt = stmt.order_by(BulkTransfer.id).limit(query.limit).offset(query.offset)
    records: list[dict[str, Any]] = []
    for transfer, sender, recipient in (await db.execute(stmt)).tuples():
        records.append(
            {
                "issuer_address": transfer.issuer_address,
                "token_type": transfer.token_type,
                "upload_id": transfer.upload_id,
                "token_address": transfer.token_address,
                "from_address": transfer.from_address,
                "from_address_personal_information": sender.personal_info
                if sender is not None
                else None,
                "to_address": transfer.to_address,
                "to_address_personal_information": recipient.personal_info
                if recipient is not None
                else None,
                "amount": transfer.amount,
                "status": transfer.status,
                "transaction_error_code": transfer.transaction_error_code,
                "transaction_error_message": transfer.transaction_error_message,
            }
        )

    return BulkTransferRecordPage(total=total, count=count, records=records)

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

from datetime import UTC, datetime
from typing import Any

import pytz
from sqlalchemy import Nullable, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from app.model.db import IDXIssueRedeem, IDXIssueRedeemEventType, IDXPersonalInfo
from app.model.schema.base import SortOrder, ValueOperator
from app.model.schema.personal_info import PersonalInfo
from app.model.schema.token import IssueRedeemSortItem, ListIssueRedeemHistoryQuery

local_tz = pytz.timezone(config.TZ)


def _to_naive_utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        value = local_tz.localize(value)
    return value.astimezone(UTC).replace(tzinfo=None)


async def query_issue_redeem_history(
    db: AsyncSession,
    token_address: str,
    issuer_address: str | None,
    event_type: IDXIssueRedeemEventType,
    query: ListIssueRedeemHistoryQuery,
) -> dict[str, Any]:
    scope = (
        IDXIssueRedeem.event_type == event_type,
        IDXIssueRedeem.token_address == token_address,
    )
    total = await db.scalar(
        select(func.count()).select_from(IDXIssueRedeem).where(*scope)
    )

    registered_name = IDXPersonalInfo._personal_info["name"].as_string()  # type: ignore[reportPrivateUsage]
    target_name = func.nullif(registered_name, "")
    stmt = (
        select(IDXIssueRedeem, Nullable(IDXPersonalInfo))
        .outerjoin(
            IDXPersonalInfo,
            and_(
                IDXPersonalInfo.issuer_address == issuer_address,
                IDXPersonalInfo.account_address == IDXIssueRedeem.target_address,
            ),
        )
        .where(*scope)
    )

    filters = []
    if query.block_timestamp_from is not None:
        filters.append(
            IDXIssueRedeem.block_timestamp >= _to_naive_utc(query.block_timestamp_from)
        )
    if query.block_timestamp_to is not None:
        filters.append(
            IDXIssueRedeem.block_timestamp <= _to_naive_utc(query.block_timestamp_to)
        )
    if query.target_address_name:
        filters.append(target_name.contains(query.target_address_name, autoescape=True))
    if query.target_address is not None:
        filters.append(IDXIssueRedeem.target_address == query.target_address)
    if query.amount is not None:
        match query.amount_operator:
            case ValueOperator.EQUAL:
                filters.append(IDXIssueRedeem.amount == query.amount)
            case ValueOperator.GTE:
                filters.append(IDXIssueRedeem.amount >= query.amount)
            case ValueOperator.LTE:
                filters.append(IDXIssueRedeem.amount <= query.amount)

    count = total
    if filters:
        stmt = stmt.where(*filters)
        count = await db.scalar(
            stmt.with_only_columns(func.count()).select_from(IDXIssueRedeem)
        )

    sort_item = query.sort_item or IssueRedeemSortItem.BLOCK_TIMESTAMP
    sort_column = {
        IssueRedeemSortItem.BLOCK_TIMESTAMP: IDXIssueRedeem.block_timestamp,
        IssueRedeemSortItem.LOCKED_ADDRESS: IDXIssueRedeem.locked_address,
        IssueRedeemSortItem.TARGET_ADDRESS: IDXIssueRedeem.target_address,
        IssueRedeemSortItem.AMOUNT: IDXIssueRedeem.amount,
        IssueRedeemSortItem.TARGET_ADDRESS_NAME: target_name,
    }[sort_item]
    ascending = query.sort_order == SortOrder.ASC
    order = sort_column.asc() if ascending else sort_column.desc()
    if sort_item == IssueRedeemSortItem.TARGET_ADDRESS_NAME:
        order = order.nulls_last()

    if sort_item == IssueRedeemSortItem.BLOCK_TIMESTAMP:
        stmt = stmt.order_by(
            order, IDXIssueRedeem.id.asc() if ascending else IDXIssueRedeem.id.desc()
        )
    else:
        stmt = stmt.order_by(
            order, IDXIssueRedeem.block_timestamp.desc(), IDXIssueRedeem.id.desc()
        )

    stmt = stmt.limit(query.limit).offset(query.offset)
    history = [
        {
            "transaction_hash": event.transaction_hash,
            "token_address": token_address,
            "locked_address": event.locked_address,
            "target_address": event.target_address,
            "target_address_personal_information": (
                personal_info.personal_info or dict.fromkeys(PersonalInfo.model_fields)
            )
            if personal_info is not None
            else None,
            "amount": event.amount,
            "block_timestamp": event.block_timestamp.replace(tzinfo=UTC)
            .astimezone(local_tz)
            .isoformat(),
        }
        for event, personal_info in (await db.execute(stmt)).tuples()
        if event.block_timestamp is not None
    ]

    return {
        "result_set": {
            "count": count,
            "offset": query.offset,
            "limit": query.limit,
            "total": total,
        },
        "history": history,
    }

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

from datetime import UTC
from typing import Any

import pytz
from sqlalchemy import Nullable, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from app.model.db import (
    BatchIssueRedeem,
    BatchIssueRedeemProcessingCategory,
    BatchIssueRedeemUpload,
    IDXPersonalInfo,
    TokenType,
)
from app.model.schema.base import SortOrder, ValueOperator
from app.model.schema.batch_issue_redeem import (
    BatchIssueRedeemSortItem,
    GetBatchIssueRedeemQuery,
)
from app.model.schema.personal_info import PersonalInfo

local_tz = pytz.timezone(config.TZ)


async def query_batch_issue_redeem_detail(
    db: AsyncSession,
    *,
    batch_id: str,
    issuer_address: str,
    token_type: TokenType,
    token_address: str,
    category: BatchIssueRedeemProcessingCategory,
    query: GetBatchIssueRedeemQuery,
) -> dict[str, Any] | None:
    batch = await db.scalar(
        select(BatchIssueRedeemUpload).where(
            BatchIssueRedeemUpload.upload_id == batch_id,
            BatchIssueRedeemUpload.issuer_address == issuer_address,
            BatchIssueRedeemUpload.token_type == token_type,
            BatchIssueRedeemUpload.token_address == token_address,
            BatchIssueRedeemUpload.category == category,
        )
    )
    if batch is None:
        return None

    stmt = select(BatchIssueRedeem).where(BatchIssueRedeem.upload_id == batch.upload_id)
    total = (
        await db.scalar(
            stmt.with_only_columns(func.count(), maintain_column_froms=True)
        )
        or 0
    )

    registered_name = IDXPersonalInfo._personal_info["name"].as_string()  # type: ignore[reportPrivateUsage]
    account_name = func.nullif(registered_name, "")
    personal_info_join = and_(
        BatchIssueRedeem.account_address == IDXPersonalInfo.account_address,
        IDXPersonalInfo.issuer_address == issuer_address,
    )
    filters = []
    if query.account_name:
        stmt = stmt.outerjoin(IDXPersonalInfo, personal_info_join)
        filters.append(account_name.contains(query.account_name, autoescape=True))
    if query.account_address:
        filters.append(
            BatchIssueRedeem.account_address.contains(
                query.account_address, autoescape=True
            )
        )
    if query.amount is not None:
        match query.amount_operator:
            case ValueOperator.EQUAL:
                filters.append(BatchIssueRedeem.amount == query.amount)
            case ValueOperator.GTE:
                filters.append(BatchIssueRedeem.amount >= query.amount)
            case ValueOperator.LTE:
                filters.append(BatchIssueRedeem.amount <= query.amount)
    if query.status is not None:
        filters.append(BatchIssueRedeem.status == query.status)

    count = total
    if filters:
        stmt = stmt.where(*filters)
        count = (
            await db.scalar(
                stmt.with_only_columns(func.count(), maintain_column_froms=True)
            )
            or 0
        )

    results: list[dict[str, Any]] = []
    if query.limit != 0 and count:
        if not query.account_name:
            stmt = stmt.outerjoin(IDXPersonalInfo, personal_info_join)
        records = stmt.add_columns(Nullable(IDXPersonalInfo))
        if query.sort_item is not None:
            sort_column = {
                BatchIssueRedeemSortItem.ACCOUNT_NAME: account_name,
                BatchIssueRedeemSortItem.ACCOUNT_ADDRESS: BatchIssueRedeem.account_address,
                BatchIssueRedeemSortItem.AMOUNT: BatchIssueRedeem.amount,
                BatchIssueRedeemSortItem.STATUS: BatchIssueRedeem.status,
            }[query.sort_item]
            order = (
                sort_column.asc()
                if query.sort_order == SortOrder.ASC
                else sort_column.desc()
            )
            records = records.order_by(order.nulls_last())
        records = (
            records.order_by(BatchIssueRedeem.id)
            .limit(query.limit)
            .offset(query.offset)
        )
        personal_info_default = dict.fromkeys(PersonalInfo.model_fields)
        results = [
            {
                "account_address": record.account_address,
                "amount": record.amount,
                "status": record.status,
                "personal_information": (
                    personal_info.personal_info
                    if personal_info is not None
                    else personal_info_default
                ),
            }
            for record, personal_info in (await db.execute(records)).tuples()
        ]

    return {
        "processed": batch.processed,
        "created": (
            batch.created.replace(tzinfo=UTC).astimezone(local_tz).isoformat()
            if batch.created is not None
            else None
        ),
        "result_set": {
            "total": total,
            "count": count,
            "limit": query.limit,
            "offset": query.offset,
        },
        "results": results,
    }

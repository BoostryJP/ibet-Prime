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

from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.model.db import (
    BatchIssueRedeem,
    BatchIssueRedeemProcessingCategory,
    BatchIssueRedeemUpload,
    IDXPersonalInfo,
    PersonalInfoDataSource,
    TokenType,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("token_path", "token_type"),
    [("bond", TokenType.IBET_STRAIGHT_BOND), ("share", TokenType.IBET_SHARE)],
)
@pytest.mark.parametrize(
    ("operation", "category"),
    [
        ("redeem", BatchIssueRedeemProcessingCategory.REDEEM),
        ("additional_issue", BatchIssueRedeemProcessingCategory.ISSUE),
    ],
)
async def test_batch_detail_query(
    async_client: AsyncClient,
    async_db: AsyncSession,
    token_path: str,
    token_type: TokenType,
    operation: str,
    category: BatchIssueRedeemProcessingCategory,
):
    issuer_address = f"0x{1:040x}"
    token_address = f"0x{2:040x}"
    addresses = [f"0x{suffix:040x}" for suffix in (0xABC, 0xABA, 0xABB, 0x123, 0x234)]
    upload_id = str(uuid4())
    async_db.add(
        BatchIssueRedeemUpload(
            upload_id=upload_id,
            issuer_address=issuer_address,
            token_type=token_type,
            token_address=token_address,
            category=category,
            processed=False,
        )
    )
    async_db.add_all(
        BatchIssueRedeem(
            upload_id=upload_id, account_address=address, amount=amount, status=status
        )
        for address, amount, status in zip(
            addresses, (30, 20, 30, 25, 20), (0, 1, 0, 2, 0), strict=True
        )
    )
    for address, issuer, name in (
        (addresses[0], issuer_address, "Group_B"),
        (addresses[1], issuer_address, "Group_A"),
        (addresses[2], issuer_address, "Alpha GroupX"),
        (addresses[3], f"0x{3:040x}", "Group_C"),
        (addresses[4], issuer_address, ""),
    ):
        personal_info = IDXPersonalInfo(
            account_address=address,
            issuer_address=issuer,
            data_source=PersonalInfoDataSource.ON_CHAIN,
        )
        personal_info.personal_info = {"name": name}
        async_db.add(personal_info)
    await async_db.commit()

    url = f"/{token_path}/tokens/{token_address}/{operation}/batch/{upload_id}"
    headers = {"issuer-address": issuer_address}
    cases: tuple[tuple[dict[str, str | int], int, list[int]], ...] = (
        (
            {
                "account_name": "Group_",
                "sort_item": "account_name",
                "offset": 1,
                "limit": 1,
            },
            2,
            [1],
        ),
        (
            {
                "account_address": "ab",
                "amount": 30,
                "status": 0,
                "sort_item": "account_address",
                "sort_order": 0,
            },
            2,
            [2, 0],
        ),
        (
            {"amount": 25, "amount_operator": 1, "sort_item": "amount"},
            3,
            [0, 2, 3],
        ),
        (
            {
                "amount": 20,
                "amount_operator": 2,
                "sort_item": "status",
                "sort_order": 0,
            },
            2,
            [4, 1],
        ),
        ({"sort_item": "account_name", "sort_order": 0}, 5, [2, 1, 0, 3, 4]),
        ({"account_name": "Group_", "offset": 0, "limit": 0}, 2, []),
        ({"offset": 5, "limit": 1}, 5, []),
        ({"account_address": "does not match"}, 0, []),
    )
    for params, count, indices in cases:
        response = await async_client.get(url, headers=headers, params=params)
        assert response.status_code == 200
        detail = response.json()
        assert detail["processed"] is False
        assert detail["created"] is not None
        assert detail["result_set"] == {
            "total": 5,
            "count": count,
            "offset": params.get("offset"),
            "limit": params.get("limit"),
        }
        assert [item["account_address"] for item in detail["results"]] == [
            addresses[index] for index in indices
        ]

    for field, value in (
        ("offset", -1),
        ("limit", -1),
        ("amount", -1),
        ("amount_operator", 3),
        ("status", 3),
        ("sort_item", "unknown"),
        ("sort_order", 2),
    ):
        response = await async_client.get(url, headers=headers, params={field: value})
        assert response.status_code == 422

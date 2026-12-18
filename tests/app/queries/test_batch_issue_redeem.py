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

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.model.db import (
    BatchIssueRedeem,
    BatchIssueRedeemProcessingCategory,
    BatchIssueRedeemUpload,
    IDXPersonalInfo,
    PersonalInfoDataSource,
    TokenType,
)
from app.model.schema.batch_issue_redeem import GetBatchIssueRedeemQuery
from app.queries.batch_issue_redeem import query_batch_issue_redeem_detail


@pytest.mark.parametrize(
    "token_type",
    [TokenType.IBET_STRAIGHT_BOND, TokenType.IBET_SHARE],
    ids=["bond", "share"],
)
@pytest.mark.parametrize("category", list(BatchIssueRedeemProcessingCategory))
class TestQueryBatchIssueRedeemDetail:
    issuer_address = "0x" + "1" * 40
    other_issuer_address = "0x" + "2" * 40
    token_address = "0x" + "3" * 40
    account_addresses = tuple(
        f"0x{suffix:040x}" for suffix in (0xABC, 0xABA, 0xABB, 0x123, 0x234)
    )
    upload_id = "0c961f7d-e1ad-40e5-988b-cca3d6009643"

    async def _prepare_batch_issue_redeem_data(
        self,
        async_db: AsyncSession,
        token_type: TokenType,
        category: BatchIssueRedeemProcessingCategory,
    ) -> None:
        async_db.add(
            BatchIssueRedeemUpload(
                upload_id=self.upload_id,
                issuer_address=self.issuer_address,
                token_type=token_type,
                token_address=self.token_address,
                category=category,
                processed=False,
            )
        )
        async_db.add_all(
            BatchIssueRedeem(
                upload_id=self.upload_id,
                account_address=address,
                amount=amount,
                status=status,
            )
            for address, amount, status in zip(
                self.account_addresses,
                (30, 20, 30, 25, 20),
                (0, 1, 0, 2, 0),
                strict=True,
            )
        )
        for address, issuer, name in (
            (self.account_addresses[0], self.issuer_address, "Group_B"),
            (self.account_addresses[1], self.issuer_address, "Group_A"),
            (self.account_addresses[2], self.issuer_address, "Alpha GroupX"),
            (self.account_addresses[3], self.other_issuer_address, "Group_C"),
            (self.account_addresses[4], self.issuer_address, ""),
        ):
            personal_info = IDXPersonalInfo(
                account_address=address,
                issuer_address=issuer,
                data_source=PersonalInfoDataSource.ON_CHAIN,
            )
            personal_info.personal_info = {"name": name}
            async_db.add(personal_info)
        await async_db.commit()

    ###########################################################################
    # Normal Case
    ###########################################################################

    # <Normal_1>
    # Name filtering, sorting, and pagination
    @pytest.mark.asyncio
    async def test_normal_1(
        self,
        async_db: AsyncSession,
        token_type: TokenType,
        category: BatchIssueRedeemProcessingCategory,
    ):
        # prepare data
        await self._prepare_batch_issue_redeem_data(async_db, token_type, category)
        params = {
            "account_name": "Group_",
            "sort_item": "account_name",
            "offset": 1,
            "limit": 1,
        }

        # request batch detail
        detail = await query_batch_issue_redeem_detail(
            async_db,
            batch_id=self.upload_id,
            issuer_address=self.issuer_address,
            token_type=token_type,
            token_address=self.token_address,
            category=category,
            query=GetBatchIssueRedeemQuery.model_validate(params),
        )

        # assertion
        assert detail is not None
        assert detail["processed"] is False
        assert detail["created"] is not None
        assert detail["result_set"] == {
            "total": 5,
            "count": 2,
            "offset": params.get("offset"),
            "limit": params.get("limit"),
        }
        assert [item["account_address"] for item in detail["results"]] == [
            self.account_addresses[1]
        ]

    # <Normal_2>
    # Address, amount, and status filters with sorting
    @pytest.mark.asyncio
    async def test_normal_2(
        self,
        async_db: AsyncSession,
        token_type: TokenType,
        category: BatchIssueRedeemProcessingCategory,
    ):
        # prepare data
        await self._prepare_batch_issue_redeem_data(async_db, token_type, category)

        for params, count, indices in (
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
        ):
            # request batch detail
            detail = await query_batch_issue_redeem_detail(
                async_db,
                batch_id=self.upload_id,
                issuer_address=self.issuer_address,
                token_type=token_type,
                token_address=self.token_address,
                category=category,
                query=GetBatchIssueRedeemQuery.model_validate(params),
            )

            # assertion
            assert detail is not None
            assert detail["processed"] is False
            assert detail["created"] is not None
            assert detail["result_set"] == {
                "total": 5,
                "count": count,
                "offset": params.get("offset"),
                "limit": params.get("limit"),
            }
            assert [item["account_address"] for item in detail["results"]] == [
                self.account_addresses[index] for index in indices
            ]

    # <Normal_3>
    # Empty results for a filter, an offset beyond the records, and a zero limit
    @pytest.mark.asyncio
    async def test_normal_3(
        self,
        async_db: AsyncSession,
        token_type: TokenType,
        category: BatchIssueRedeemProcessingCategory,
    ):
        # prepare data
        await self._prepare_batch_issue_redeem_data(async_db, token_type, category)

        for params, count in (
            ({"account_name": "Group_", "offset": 0, "limit": 0}, 2),
            ({"offset": 5, "limit": 1}, 5),
            ({"account_address": "does not match"}, 0),
        ):
            # request batch detail
            detail = await query_batch_issue_redeem_detail(
                async_db,
                batch_id=self.upload_id,
                issuer_address=self.issuer_address,
                token_type=token_type,
                token_address=self.token_address,
                category=category,
                query=GetBatchIssueRedeemQuery.model_validate(params),
            )

            # assertion
            assert detail is not None
            assert detail["processed"] is False
            assert detail["created"] is not None
            assert detail["result_set"] == {
                "total": 5,
                "count": count,
                "offset": params.get("offset"),
                "limit": params.get("limit"),
            }
            assert detail["results"] == []

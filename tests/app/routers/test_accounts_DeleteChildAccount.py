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
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.model.db import (
    Account,
    AccountRsaStatus,
    ChildAccount,
    IDXPersonalInfo,
    IDXPersonalInfoHistory,
    PersonalInfoDataSource,
    PersonalInfoEventType,
)
from app.utils.e2ee_utils import E2EEUtils
from tests.account_config import default_eth_account


class TestDeleteChildAccount:
    issuer_address = "0x89082C5dEcB1Ad23eda99B692A9B594F7044B846"
    child_account_address = "0x9f07d281F2f78891637cD72C7a4a1b5da309449A"

    # Target API endpoint
    base_url = "/accounts/{}/child_accounts/{}"

    ###########################################################################
    # Normal Case
    ###########################################################################

    # <Normal_1>
    @pytest.mark.asyncio
    @pytest.mark.parametrize("has_personal_info", [True, False])
    async def test_normal_1(
        self,
        async_client: AsyncClient,
        async_db: AsyncSession,
        has_personal_info: bool,
    ):
        # Prepare data
        _account = Account()
        _account.keyfile = default_eth_account("user1")["keyfile_json"]
        _account.eoa_password = E2EEUtils.encrypt("password")
        _account.rsa_status = AccountRsaStatus.UNSET.value
        _account.is_deleted = False
        _account.issuer_address = self.issuer_address
        async_db.add(_account)

        _child_account = ChildAccount()
        _child_account.issuer_address = self.issuer_address
        _child_account.child_account_index = 1
        _child_account.child_account_address = self.child_account_address
        async_db.add(_child_account)

        _off_personal_info = IDXPersonalInfo()
        _off_personal_info.issuer_address = self.issuer_address
        _off_personal_info.account_address = self.child_account_address
        _off_personal_info.personal_info = {
            "key_manager": "SELF",
            "name": "name_test",
            "postal_code": "postal_code_test",
            "address": "address_test",
            "email": "email_test",
            "birth": "birth_test",
            "is_corporate": False,
            "tax_category": 10,
        }
        _off_personal_info.data_source = PersonalInfoDataSource.OFF_CHAIN
        if has_personal_info:
            async_db.add(_off_personal_info)

        for event_type in PersonalInfoEventType:
            _history = IDXPersonalInfoHistory()
            _history.issuer_address = self.issuer_address
            _history.account_address = self.child_account_address
            _history.event_type = event_type
            _history.personal_info = _off_personal_info.personal_info
            async_db.add(_history)

        other_address = default_eth_account("user2")["address"]
        remaining_history_ids: list[int] = []
        for issuer_address, account_address in [
            (other_address, self.child_account_address),
            (self.issuer_address, other_address),
        ]:
            _history = IDXPersonalInfoHistory()
            _history.issuer_address = issuer_address
            _history.account_address = account_address
            _history.event_type = PersonalInfoEventType.REGISTER
            _history.personal_info = _off_personal_info.personal_info
            async_db.add(_history)
            await async_db.flush()
            remaining_history_ids.append(_history.id)

        await async_db.commit()

        # Call API
        resp = await async_client.delete(self.base_url.format(self.issuer_address, 1))

        # Assertion
        assert resp.status_code == 200

        assert (await async_db.scalars(select(ChildAccount).limit(1))).first() is None
        assert (
            await async_db.scalars(select(IDXPersonalInfo).limit(1))
        ).first() is None
        assert (
            await async_db.scalars(
                select(IDXPersonalInfoHistory.id).order_by(IDXPersonalInfoHistory.id)
            )
        ).all() == remaining_history_ids

    ###########################################################################
    # Error Case
    ###########################################################################

    # <Error_1>
    # 404: Issuer does not exist
    @pytest.mark.asyncio
    async def test_error_1(self, async_client: AsyncClient, async_db: AsyncSession):
        # Call API
        resp = await async_client.delete(self.base_url.format(self.issuer_address, 1))

        # Assertion
        assert resp.status_code == 404
        assert resp.json() == {
            "meta": {"code": 1, "title": "NotFound"},
            "detail": "issuer does not exist",
        }

    # <Error_2>
    # 404: Issuer does not exist
    @pytest.mark.asyncio
    async def test_error_2(self, async_client: AsyncClient, async_db: AsyncSession):
        # Prepare data
        _account = Account()
        _account.keyfile = default_eth_account("user1")["keyfile_json"]
        _account.eoa_password = E2EEUtils.encrypt("password")
        _account.rsa_status = AccountRsaStatus.UNSET.value
        _account.is_deleted = False
        _account.issuer_address = self.issuer_address
        async_db.add(_account)
        await async_db.commit()

        # Call API
        resp = await async_client.delete(self.base_url.format(self.issuer_address, 1))

        # Assertion
        assert resp.status_code == 404
        assert resp.json() == {
            "meta": {"code": 1, "title": "NotFound"},
            "detail": "child account does not exist",
        }

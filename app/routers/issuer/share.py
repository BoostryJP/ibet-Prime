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

import json
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, List, Optional, Sequence

import pytz
from eth_keyfile.keyfile import decode_keyfile_json
from fastapi import APIRouter, Header, Path, Query, Request
from fastapi.exceptions import HTTPException
from sqlalchemy import (
    Integer,
    Nullable,
    String,
    and_,
    asc,
    case,
    cast,
    desc,
    distinct,
    func,
    literal,
    literal_column,
    null,
    or_,
    select,
)
from sqlalchemy.orm import aliased, defer
from sqlalchemy.sql.functions import coalesce

import config
from app import log
from app.database import DBAsyncSession
from app.exceptions import (
    AuthorizationError,
    BatchPersonalInfoRegistrationValidationError,
    ContractRevertError,
    InvalidParameterError,
    InvalidUploadErrorDetail,
    MultipleTokenTransferNotAllowedError,
    NonTransferableTokenError,
    OperationNotAllowedStateError,
    OperationNotSupportedVersionError,
    PersonalInfoExceedsSizeLimit,
    RecordErrorDetail,
    SendTransactionError,
    TokenNotExistError,
)
from app.model.db import (
    UTXO,
    Account,
    AvaIbetWSTTx,
    BatchIssueRedeem,
    BatchIssueRedeemProcessingCategory,
    BatchIssueRedeemUpload,
    BatchRegisterPersonalInfo,
    BatchRegisterPersonalInfoUpload,
    BatchRegisterPersonalInfoUploadStatus,
    BulkTransfer,
    BulkTransferUpload,
    EthIbetWSTTx,
    IbetWSTBlockchain,
    IbetWSTTxParamsDeploy,
    IbetWSTTxStatus,
    IbetWSTTxType,
    IbetWSTVersion,
    IDXIssueRedeem,
    IDXIssueRedeemEventType,
    IDXIssueRedeemSortItem,
    IDXLock,
    IDXLockedPosition,
    IDXPersonalInfo,
    IDXPersonalInfoHistory,
    IDXPosition,
    IDXTransfer,
    IDXTransferApproval,
    IDXTransferApprovalsSortItem,
    IDXUnlock,
    PersonalInfoDataSource as PersonalInfoDataSourceEnum,
    PersonalInfoEventType,
    ScheduledEvents,
    ScheduledEventStatus,
    Token,
    TokenHolderExtraInfo,
    TokenStatus,
    TokenType,
    TokenUpdateOperationCategory,
    TokenUpdateOperationLog,
    TokenVersion,
    TransferApprovalHistory,
    TransferApprovalOperationType,
    UpdateToken,
)
from app.model.ibet import (
    IbetSecurityTokenEscrow,
    IbetShareContract,
    PersonalInfoContract,
    TokenListContract,
)
from app.model.ibet.tx_params.ibet_security_token_escrow import (
    ApproveTransferParams as EscrowApproveTransferParams,
)
from app.model.ibet.tx_params.ibet_share import (
    AdditionalIssueParams,
    ApproveTransferParams,
    CancelTransferParams,
    ForcedTransferParams,
    RedeemParams,
    UpdateParams,
)
from app.model.schema import (
    BatchIssueRedeemUploadIdResponse,
    BatchRegisterPersonalInfoUploadResponse,
    BulkTransferUploadIdResponse,
    BulkTransferUploadRecordResponse,
    BulkTransferUploadResponse,
    DeleteScheduledEventQuery,
    GetBatchIssueRedeemResponse,
    GetBatchRegisterPersonalInfoResponse,
    HolderCountResponse,
    HolderResponse,
    HoldersResponse,
    IbetShareAdditionalIssue,
    IbetShareBulkTransferRequest,
    IbetShareCreate,
    IbetShareRedeem,
    IbetShareResponse,
    IbetShareScheduledUpdate,
    IbetShareTransfer,
    IbetShareUpdate,
    IssueRedeemHistoryResponse,
    IssueTokenResponse,
    ListAdditionalIssuanceHistoryQuery,
    ListAllAdditionalIssueUploadQuery,
    ListAllHoldersQuery,
    ListAllHoldersSortItem,
    ListAllPersonalInfoBatchRegistrationUploadQuery,
    ListAllRedeemUploadQuery,
    ListAllTokenLockEventsQuery,
    ListAllTokenLockEventsResponse,
    ListAllTokenLockEventsSortItem,
    ListBatchIssueRedeemUploadResponse,
    ListBatchIssueRedeemUploadResponseWithResult,
    ListBatchRegisterPersonalInfoUploadResponse,
    ListBulkTransferQuery,
    ListBulkTransferUploadQuery,
    ListRedeemHistoryQuery,
    ListSpecificTokenTransferApprovalHistoryQuery,
    ListTokenHistorySortItem,
    ListTokenOperationLogHistoryQuery,
    ListTokenOperationLogHistoryResponse,
    ListTransferApprovalHistoryQuery,
    ListTransferApprovalHistorySortItem,
    ListTransferHistoryQuery,
    ListTransferHistorySortItem,
    LockEventCategory,
    PersonalInfoDataSource,
    RegisterHolderExtraInfoRequest,
    RegisterPersonalInfoRequest,
    ScheduledEventIdListResponse,
    ScheduledEventIdResponse,
    ScheduledEventResponse,
    TransferApprovalHistoryResponse,
    TransferApprovalsResponse,
    TransferApprovalTokenDetailResponse,
    TransferHistoryResponse,
    UpdateTransferApprovalOperationType,
    UpdateTransferApprovalRequest,
)
from app.model.schema.base import KeyManagerType, ValueOperator
from app.utils.check_utils import (
    address_is_valid_address,
    check_auth,
    eoa_password_is_encrypted_value,
    validate_headers,
)
from app.utils.docs_utils import get_routers_responses
from app.utils.fastapi_utils import json_response
from app.utils.ibet_contract_utils import AsyncContractUtils
from avalanche_config import AVA_MASTER_ACCOUNT_ADDRESS
from eth_config import ETH_MASTER_ACCOUNT_ADDRESS

router = APIRouter(
    prefix="/share",
    tags=["share"],
)

LOG = log.get_logger()
local_tz = pytz.timezone(config.TZ)
utc_tz = pytz.timezone("UTC")


def _resolve_ibet_wst_blockchains(
    ibet_wst_blockchains: Sequence[str | IbetWSTBlockchain] | None,
) -> list[IbetWSTBlockchain]:
    blockchains = ibet_wst_blockchains
    if not blockchains:
        blockchains = [IbetWSTBlockchain.ETHEREUM]
    return list(
        dict.fromkeys(
            [IbetWSTBlockchain(str(blockchain)) for blockchain in blockchains]
        )
    )


async def _is_ibet_wst_deploy_in_progress(
    db: DBAsyncSession, tx_id: str | None
) -> bool:
    """
    Check if there is an in-progress IbetWST deployment transaction with the given tx_id
    """

    if tx_id is None:
        return False

    # Check Ethereum IbetWST deployment transaction
    in_progress_cond = or_(
        EthIbetWSTTx.status.in_([IbetWSTTxStatus.PENDING, IbetWSTTxStatus.SENT]),
        and_(
            EthIbetWSTTx.status == IbetWSTTxStatus.SUCCEEDED,
            EthIbetWSTTx.finalized.is_not(True),
        ),
    )
    eth_deploy_tx = (
        await db.scalars(
            select(EthIbetWSTTx)
            .where(
                and_(
                    EthIbetWSTTx.tx_id == tx_id,
                    EthIbetWSTTx.tx_type == IbetWSTTxType.DEPLOY,
                    in_progress_cond,
                )
            )
            .limit(1)
        )
    ).first()
    if eth_deploy_tx is not None:
        return True

    # Check Avalanche IbetWST deployment transaction
    in_progress_cond = or_(
        AvaIbetWSTTx.status.in_([IbetWSTTxStatus.PENDING, IbetWSTTxStatus.SENT]),
        and_(
            AvaIbetWSTTx.status == IbetWSTTxStatus.SUCCEEDED,
            AvaIbetWSTTx.finalized.is_not(True),
        ),
    )
    ava_deploy_tx = (
        await db.scalars(
            select(AvaIbetWSTTx)
            .where(
                and_(
                    AvaIbetWSTTx.tx_id == tx_id,
                    AvaIbetWSTTx.tx_type == IbetWSTTxType.DEPLOY,
                    in_progress_cond,
                )
            )
            .limit(1)
        )
    ).first()
    return ava_deploy_tx is not None


def _decode_private_key(
    keyfile_json: dict[str, Any],
    decrypt_password: str,
) -> bytes:
    return decode_keyfile_json(
        raw_keyfile_json=keyfile_json,
        password=decrypt_password.encode("utf-8"),
    )


# POST: /share/tokens
@router.post(
    "/tokens",
    operation_id="IssueShareToken",
    response_model=IssueTokenResponse,
    responses=get_routers_responses(AuthorizationError, 422, SendTransactionError),
)
async def issue_share_token(
    db: DBAsyncSession,
    request: Request,
    token: IbetShareCreate,
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Deploy a new ibetShare token and register it with the issuer.

    Token deployment completes before a successful response.
    Supplying update attributes returns a pending token status until initial setup completes.
    Poll the token endpoint before using operations that require a ready token.
    IbetWST activation is accepted for the requested blockchains and can be monitored through the token endpoints.

    Authentication accepts a valid EOA password or issuer auth token.

    Errors:
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 422: a request header or body is invalid, or an encrypted EOA password cannot be decoded.
    - 503 `SendTransactionError` (code 2): token deployment or token-list registration could not be sent.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Deploy
    _symbol = token.symbol if token.symbol is not None else ""
    _dividends = token.dividends if token.dividends is not None else 0
    _dividend_record_date = (
        token.dividend_record_date if token.dividend_record_date is not None else ""
    )
    _dividend_payment_date = (
        token.dividend_payment_date if token.dividend_payment_date is not None else ""
    )
    _cancellation_date = (
        token.cancellation_date if token.cancellation_date is not None else ""
    )
    arguments = [
        token.name,
        _symbol,
        token.issue_price,
        token.total_supply,
        int(Decimal(str(_dividends)) * Decimal("10000000000000")),
        _dividend_record_date,
        _dividend_payment_date,
        _cancellation_date,
        token.principal_value,
    ]
    try:
        contract_address, abi, tx_hash = await IbetShareContract().create(
            args=arguments, tx_sender=issuer_address, tx_sender_key=private_key
        )
    except SendTransactionError:
        raise SendTransactionError("failed to send transaction")

    # Check need update
    update_items = [
        "tradable_exchange_contract_address",
        "personal_info_contract_address",
        "require_personal_info_registered",
        "transferable",
        "status",
        "is_offering",
        "contact_information",
        "privacy_policy",
        "transfer_approval_required",
        "is_canceled",
    ]
    token_dict = token.__dict__
    is_update = False
    for key in update_items:
        item = token_dict.get(key)
        if item is not None:
            is_update = True
            break

    if is_update:
        # Register token for the update batch
        _update_token = UpdateToken()
        _update_token.token_address = contract_address
        _update_token.issuer_address = issuer_address
        _update_token.type = TokenType.IBET_SHARE
        _update_token.arguments = dict(token_dict)
        _update_token.status = 0  # pending
        _update_token.trigger = "Issue"
        db.add(_update_token)

        token_status = TokenStatus.PENDING
    else:
        # Register token_address token list
        try:
            await TokenListContract(str(config.TOKEN_LIST_CONTRACT_ADDRESS)).register(
                token_address=contract_address,
                token_template=TokenType.IBET_SHARE,
                tx_sender=issuer_address,
                tx_sender_key=private_key,
            )
        except SendTransactionError, ContractRevertError:
            raise SendTransactionError("failed to register token address token list")

        # Insert initial position data
        _position = IDXPosition()
        _position.token_address = contract_address
        _position.account_address = issuer_address
        _position.balance = token.total_supply
        _position.exchange_balance = 0
        _position.exchange_commitment = 0
        _position.pending_transfer = 0
        db.add(_position)

        # Insert issuer's UTXO data
        block = await AsyncContractUtils.get_block_by_transaction_hash(tx_hash)
        _utxo = UTXO()
        _utxo.transaction_hash = tx_hash
        _utxo.account_address = issuer_address
        _utxo.token_address = contract_address
        _utxo.amount = token.total_supply
        _utxo.block_number = block["number"]  # type: ignore
        _utxo.block_timestamp = datetime.fromtimestamp(block["timestamp"], UTC).replace(  # type: ignore
            tzinfo=None
        )
        db.add(_utxo)

        token_status = TokenStatus.SUCCEEDED

    # Register token data
    _token = Token()
    _token.type = TokenType.IBET_SHARE
    _token.tx_hash = tx_hash
    _token.issuer_address = issuer_address
    _token.token_address = contract_address
    _token.abi = abi
    _token.token_status = token_status
    _token.version = TokenVersion.V_25_09
    if token.activate_ibet_wst and token.ibet_wst_name is not None:
        ibet_wst_blockchains = _resolve_ibet_wst_blockchains(token.ibet_wst_blockchains)

        # Activate IbetWST on requested blockchains.
        for ibet_wst_blockchain in ibet_wst_blockchains:
            _token.set_ibet_wst_activated(ibet_wst_blockchain, True)

        _token.ibet_wst_version = IbetWSTVersion.V_1
        _token.ibet_wst_name = token.ibet_wst_name

        tx_id = str(uuid.uuid4())
        _token.ibet_wst_tx_id = tx_id

        # Register Ethereum IbetWST deployment transaction if ethereum is selected.
        if IbetWSTBlockchain.ETHEREUM in ibet_wst_blockchains:
            _ibet_wst_tx = EthIbetWSTTx()
            _ibet_wst_tx.tx_id = tx_id
            _ibet_wst_tx.tx_type = IbetWSTTxType.DEPLOY
            _ibet_wst_tx.version = IbetWSTVersion.V_1
            _ibet_wst_tx.status = IbetWSTTxStatus.PENDING
            _ibet_wst_tx.tx_params = IbetWSTTxParamsDeploy(
                name=token.ibet_wst_name, initial_owner=issuer_address
            )
            assert ETH_MASTER_ACCOUNT_ADDRESS is not None
            _ibet_wst_tx.tx_sender = ETH_MASTER_ACCOUNT_ADDRESS
            db.add(_ibet_wst_tx)

        # Register Avalanche IbetWST deployment transaction if avalanche is selected.
        if IbetWSTBlockchain.AVALANCHE in ibet_wst_blockchains:
            _ibet_wst_tx = AvaIbetWSTTx()
            _ibet_wst_tx.tx_id = tx_id
            _ibet_wst_tx.tx_type = IbetWSTTxType.DEPLOY
            _ibet_wst_tx.version = IbetWSTVersion.V_1
            _ibet_wst_tx.status = IbetWSTTxStatus.PENDING
            _ibet_wst_tx.tx_params = IbetWSTTxParamsDeploy(
                name=token.ibet_wst_name, initial_owner=issuer_address
            )
            assert AVA_MASTER_ACCOUNT_ADDRESS is not None
            _ibet_wst_tx.tx_sender = AVA_MASTER_ACCOUNT_ADDRESS
            db.add(_ibet_wst_tx)

    db.add(_token)

    # Register operation log
    operation_log = TokenUpdateOperationLog()
    operation_log.token_address = contract_address
    operation_log.issuer_address = issuer_address
    operation_log.type = TokenType.IBET_SHARE
    operation_log.arguments = token.model_dump()
    operation_log.original_contents = None
    operation_log.operation_category = TokenUpdateOperationCategory.ISSUE
    db.add(operation_log)

    await db.commit()

    return json_response(
        {
            "token_address": _token.token_address,
            "token_status": token_status,
            "contract_version": _token.version,
        }
    )


# GET: /share/tokens
@router.get(
    "/tokens",
    operation_id="ListAllShareTokens",
    response_model=List[IbetShareResponse],
    responses=get_routers_responses(422),
)
async def list_all_share_tokens(
    db: DBAsyncSession,
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List issued ibetShare tokens and their current contract attributes.

    The optional `issuer-address` header filters results to one issuer.
    IbetWST activation, deployment, and address metadata are included for all supported blockchains, with legacy Ethereum fields retained for compatibility.

    Errors:
    - 422: the optional issuer address header is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Get issued token list
    if issuer_address is None:
        tokens: Sequence[Token] = (
            await db.scalars(
                select(Token)
                .options(defer(Token.abi))
                .where(Token.type == TokenType.IBET_SHARE)
            )
        ).all()
    else:
        tokens: Sequence[Token] = (
            await db.scalars(
                select(Token)
                .options(defer(Token.abi))
                .where(
                    and_(
                        Token.type == TokenType.IBET_SHARE,
                        Token.issuer_address == issuer_address,
                    )
                )
            )
        ).all()

    share_tokens: list[dict[str, Any]] = []
    for token in tokens:
        # Get response data from contract
        share_token = (await IbetShareContract(token.token_address).get()).__dict__
        share_token.pop("contract_name")

        # Set other response items
        assert token.created is not None
        share_token["issue_datetime"] = (
            pytz.timezone("UTC")
            .localize(token.created)
            .astimezone(local_tz)
            .isoformat()
        )
        share_token["token_status"] = token.token_status
        share_token["contract_version"] = token.version
        share_token["ibet_wst_version"] = token.ibet_wst_version
        share_token["ibet_wst_name"] = token.ibet_wst_name
        share_token["ibet_wst_settings_by_blockchain"] = {
            "activated": token.ibet_wst_activated_by_blockchain,
            "deployed": token.ibet_wst_deployed_by_blockchain,
            "address": token.ibet_wst_address_by_blockchain,
        }

        # NOTE:
        # ibet_wst_activated, ibet_wst_deployed, and ibet_wst_address are set based on the Ethereum blockchain for backward compatibility.
        # These items will be removed in the future.
        share_token["ibet_wst_activated"] = token.is_ibet_wst_activated(
            IbetWSTBlockchain.ETHEREUM
        )
        share_token["ibet_wst_deployed"] = token.is_ibet_wst_deployed(
            IbetWSTBlockchain.ETHEREUM
        )
        share_token["ibet_wst_address"] = token.get_ibet_wst_address(
            IbetWSTBlockchain.ETHEREUM
        )

        share_tokens.append(share_token)

    return json_response(share_tokens)


# GET: /share/tokens/{token_address}
@router.get(
    "/tokens/{token_address}",
    operation_id="RetrieveShareToken",
    response_model=IbetShareResponse,
    responses=get_routers_responses(InvalidParameterError, 404),
)
async def retrieve_share_token(
    db: DBAsyncSession, token_address: Annotated[str, Path()]
):
    """Retrieve one issued ibetShare token.

    The response includes issuance metadata, current contract attributes, and IbetWST status for each supported blockchain.
    Failed tokens are treated as missing.
    Pending tokens are temporarily unavailable until initial setup completes.
    Retry the request after the token becomes ready.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token exists but its initial update processing is still pending.
    - 404: no non-failed ibetShare token exists at `token_address`.
    """
    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get response data from contract
    share_token = (await IbetShareContract(token_address).get()).__dict__
    share_token.pop("contract_name")

    # Set other response items
    assert _token.created is not None
    share_token["issue_datetime"] = (
        pytz.timezone("UTC").localize(_token.created).astimezone(local_tz).isoformat()
    )
    share_token["token_status"] = _token.token_status
    share_token["contract_version"] = _token.version
    share_token["ibet_wst_version"] = _token.ibet_wst_version
    share_token["ibet_wst_name"] = _token.ibet_wst_name
    share_token["ibet_wst_settings_by_blockchain"] = {
        "activated": _token.ibet_wst_activated_by_blockchain,
        "deployed": _token.ibet_wst_deployed_by_blockchain,
        "address": _token.ibet_wst_address_by_blockchain,
    }

    # NOTE:
    # ibet_wst_activated, ibet_wst_deployed, and ibet_wst_address are set based on the Ethereum blockchain for backward compatibility.
    # These items will be removed in the future.
    share_token["ibet_wst_activated"] = _token.is_ibet_wst_activated(
        IbetWSTBlockchain.ETHEREUM
    )
    share_token["ibet_wst_deployed"] = _token.is_ibet_wst_deployed(
        IbetWSTBlockchain.ETHEREUM
    )
    share_token["ibet_wst_address"] = _token.get_ibet_wst_address(
        IbetWSTBlockchain.ETHEREUM
    )

    return json_response(share_token)


# POST: /share/tokens/{token_address}
@router.post(
    "/tokens/{token_address}",
    operation_id="UpdateShareToken",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        OperationNotSupportedVersionError,
        OperationNotAllowedStateError,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def update_share_token(
    db: DBAsyncSession,
    request: Request,
    update_data: IbetShareUpdate,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Update an issued ibetShare token.

    A successful response means the requested contract attributes have been updated.
    Requested IbetWST activation continues after the response.
    Monitor activation and deployment status through the token endpoints.

    Authentication accepts a valid EOA password or issuer auth token.
    The token must be owned by the authenticated issuer and must not be failed or pending.
    Contract versions before 24.6 cannot change personal-information requirements, and versions before 25.9 cannot activate IbetWST.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable while its initial update is pending.
    - 400 `OperationNotSupportedVersionError` (code 6): a requested field is unsupported by the token's contract version.
    - 400 `OperationNotAllowedStateError` (code 102): an earlier IbetWST deployment is still in progress.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a request header or body is invalid, or an encrypted EOA password cannot be decoded.
    - 503 `SendTransactionError` (code 2): the token update transaction could not be sent or reverted.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Verify that the token version supports the operation
    if _token.version < TokenVersion.V_24_06:
        if update_data.require_personal_info_registered is not None:
            raise OperationNotSupportedVersionError(
                f"the operation is not supported in {_token.version}"
            )

    if _token.version < TokenVersion.V_25_09:
        if update_data.activate_ibet_wst is not None:
            raise OperationNotSupportedVersionError(
                f"the operation is not supported in {_token.version}"
            )

    # Send transaction
    try:
        token_contract = IbetShareContract(token_address)
        original_contents = (await token_contract.get()).__dict__
        tx_params = UpdateParams(
            cancellation_date=update_data.cancellation_date,
            dividend_record_date=update_data.dividend_record_date,
            dividend_payment_date=update_data.dividend_payment_date,
            dividends=update_data.dividends,
            tradable_exchange_contract_address=update_data.tradable_exchange_contract_address,
            personal_info_contract_address=update_data.personal_info_contract_address,
            require_personal_info_registered=update_data.require_personal_info_registered,
            transferable=update_data.transferable,
            status=update_data.status,
            is_offering=update_data.is_offering,
            contact_information=update_data.contact_information,
            privacy_policy=update_data.privacy_policy,
            transfer_approval_required=update_data.transfer_approval_required,
            principal_value=update_data.principal_value,
            is_canceled=update_data.is_canceled,
            memo=update_data.memo,
        )
        await token_contract.update(
            tx_params=tx_params,
            tx_sender=issuer_address,
            tx_sender_key=private_key,
        )
    except SendTransactionError, ContractRevertError:
        raise SendTransactionError("failed to send transaction")

    # Activate IbetWST
    if update_data.activate_ibet_wst:
        ibet_wst_blockchains = _resolve_ibet_wst_blockchains(
            update_data.ibet_wst_blockchains
        )
        activate_blockchains = [
            blockchain
            for blockchain in ibet_wst_blockchains
            if not _token.is_ibet_wst_activated(blockchain)
        ]
        if len(activate_blockchains) > 0:
            # Check if there is an in-progress IbetWST deployment transaction.
            # If so, reject the request to avoid conflicts.
            if await _is_ibet_wst_deploy_in_progress(db, _token.ibet_wst_tx_id):
                raise OperationNotAllowedStateError(
                    102,
                    "IbetWST activation is in progress",
                )

            # Activate IbetWST on requested blockchains.
            already_activated = any(
                _token.is_ibet_wst_activated(blockchain)
                for blockchain in IbetWSTBlockchain
            )
            for blockchain in activate_blockchains:
                _token.set_ibet_wst_activated(blockchain, True)

            # Check if IbetWST is already activated on any blockchain.
            # If not, set the IbetWST version and name.
            if not already_activated:
                _token.ibet_wst_version = IbetWSTVersion.V_1
                _token.ibet_wst_name = update_data.ibet_wst_name

            tx_id = str(uuid.uuid4())
            _token.ibet_wst_tx_id = tx_id

            # Register Ethereum IbetWST deployment transaction if ethereum is selected.
            if IbetWSTBlockchain.ETHEREUM in activate_blockchains:
                _ibet_wst_tx = EthIbetWSTTx()
                _ibet_wst_tx.tx_id = tx_id
                _ibet_wst_tx.tx_type = IbetWSTTxType.DEPLOY
                _ibet_wst_tx.version = IbetWSTVersion.V_1
                _ibet_wst_tx.status = IbetWSTTxStatus.PENDING
                assert _token.ibet_wst_name is not None
                _ibet_wst_tx.tx_params = IbetWSTTxParamsDeploy(
                    name=_token.ibet_wst_name, initial_owner=issuer_address
                )
                assert ETH_MASTER_ACCOUNT_ADDRESS is not None
                _ibet_wst_tx.tx_sender = ETH_MASTER_ACCOUNT_ADDRESS
                db.add(_ibet_wst_tx)

            # Register Avalanche IbetWST deployment transaction if avalanche is selected.
            if IbetWSTBlockchain.AVALANCHE in activate_blockchains:
                _ibet_wst_tx = AvaIbetWSTTx()
                _ibet_wst_tx.tx_id = tx_id
                _ibet_wst_tx.tx_type = IbetWSTTxType.DEPLOY
                _ibet_wst_tx.version = IbetWSTVersion.V_1
                _ibet_wst_tx.status = IbetWSTTxStatus.PENDING
                assert _token.ibet_wst_name is not None
                _ibet_wst_tx.tx_params = IbetWSTTxParamsDeploy(
                    name=_token.ibet_wst_name, initial_owner=issuer_address
                )
                assert AVA_MASTER_ACCOUNT_ADDRESS is not None
                _ibet_wst_tx.tx_sender = AVA_MASTER_ACCOUNT_ADDRESS
                db.add(_ibet_wst_tx)

    # Register operation log
    operation_log = TokenUpdateOperationLog()
    operation_log.token_address = token_address
    operation_log.issuer_address = issuer_address
    operation_log.type = TokenType.IBET_SHARE
    operation_log.arguments = tx_params.model_dump(exclude_none=True)
    operation_log.original_contents = original_contents
    operation_log.operation_category = TokenUpdateOperationCategory.UPDATE
    db.add(operation_log)

    await db.commit()
    return


# GET: /share/tokens/{token_address}/history
@router.get(
    "/tokens/{token_address}/history",
    operation_id="ListShareOperationLogHistory",
    response_model=ListTokenOperationLogHistoryResponse,
    responses=get_routers_responses(422),
)
async def list_share_operation_log_history(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    request_query: Annotated[ListTokenOperationLogHistoryQuery, Query()],
):
    """List ibetShare token operation history.

    Results can be filtered by operation category, modified content, and creation time range.
    The response reports unfiltered and filtered counts and applies stable sorting and pagination.

    Errors:
    - 422: a query parameter is invalid.
    """
    stmt = select(TokenUpdateOperationLog).where(
        and_(
            TokenUpdateOperationLog.type == TokenType.IBET_SHARE,
            TokenUpdateOperationLog.token_address == token_address,
        )
    )
    total = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(TokenUpdateOperationLog)
        .order_by(None)
    )

    if request_query.operation_category:
        stmt = stmt.where(
            TokenUpdateOperationLog.operation_category
            == request_query.operation_category
        )
    if request_query.modified_contents:
        stmt = stmt.where(
            cast(TokenUpdateOperationLog.arguments, String).like(
                "%" + request_query.modified_contents + "%"
            )
        )
    if request_query.created_from:
        _created_from = datetime.strptime(
            request_query.created_from + ".000000", "%Y-%m-%d %H:%M:%S.%f"
        )
        stmt = stmt.where(
            TokenUpdateOperationLog.created
            >= local_tz.localize(_created_from).astimezone(utc_tz).replace(tzinfo=None)
        )
    if request_query.created_to:
        _created_to = datetime.strptime(
            request_query.created_to + ".999999", "%Y-%m-%d %H:%M:%S.%f"
        )
        stmt = stmt.where(
            TokenUpdateOperationLog.created
            <= local_tz.localize(_created_to).astimezone(utc_tz).replace(tzinfo=None)
        )

    count = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(TokenUpdateOperationLog)
        .order_by(None)
    )

    # Sort
    match request_query.sort_item:
        case ListTokenHistorySortItem.operation_category:
            sort_attr = TokenUpdateOperationLog.operation_category
        case _:
            sort_attr = TokenUpdateOperationLog.created

    if request_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
    if request_query.sort_item != ListTokenHistorySortItem.created:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(TokenUpdateOperationLog.created))

    # Pagination
    if request_query.limit is not None:
        stmt = stmt.limit(request_query.limit)
    if request_query.offset is not None:
        stmt = stmt.offset(request_query.offset)

    history: Sequence[TokenUpdateOperationLog] = (await db.scalars(stmt)).all()

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": request_query.offset,
                "limit": request_query.limit,
                "total": total,
            },
            "history": [
                {
                    "original_contents": h.original_contents,
                    "modified_contents": h.arguments,
                    "operation_category": h.operation_category,
                    "created": utc_tz.localize(h.created).astimezone(local_tz)
                    if h.created
                    else None,
                }
                for h in history
            ],
        }
    )


# GET: /share/tokens/{token_address}/additional_issue
@router.get(
    "/tokens/{token_address}/additional_issue",
    operation_id="ListShareAdditionalIssuanceHistory",
    response_model=IssueRedeemHistoryResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_share_additional_issuance_history(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    request_query: Annotated[ListAdditionalIssuanceHistoryQuery, Query()],
):
    """List additional-issuance events for an ibetShare token.

    Results support sorting and pagination.
    The token must exist, must not be failed, and must not be pending initial update processing.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable while its initial update is pending.
    - 404: no non-failed ibetShare token exists at `token_address`.
    - 422: a query parameter is invalid.
    """
    # Get token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get history record
    stmt = select(IDXIssueRedeem).where(
        and_(
            IDXIssueRedeem.event_type == IDXIssueRedeemEventType.ISSUE,
            IDXIssueRedeem.token_address == token_address,
        )
    )
    total = await db.scalar(
        stmt.with_only_columns(func.count()).select_from(IDXIssueRedeem).order_by(None)
    )
    count = total

    # Sort
    match request_query.sort_item:
        case IDXIssueRedeemSortItem.LOCKED_ADDRESS:
            sort_attr = IDXIssueRedeem.locked_address
        case IDXIssueRedeemSortItem.TARGET_ADDRESS:
            sort_attr = IDXIssueRedeem.target_address
        case IDXIssueRedeemSortItem.AMOUNT:
            sort_attr = IDXIssueRedeem.amount
        case _:
            sort_attr = IDXIssueRedeem.block_timestamp

    if request_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
        if request_query.sort_item == IDXIssueRedeemSortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(IDXIssueRedeem.id)
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
        if request_query.sort_item == IDXIssueRedeemSortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(desc(IDXIssueRedeem.id))
    if request_query.sort_item != IDXIssueRedeemSortItem.BLOCK_TIMESTAMP:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(IDXIssueRedeem.block_timestamp))

    # Pagination
    if request_query.limit is not None:
        stmt = stmt.limit(request_query.limit)
    if request_query.offset is not None:
        stmt = stmt.offset(request_query.offset)

    _events: Sequence[IDXIssueRedeem] = (await db.scalars(stmt)).all()

    history: list[dict[str, Any]] = []
    for _event in _events:
        if _event.block_timestamp is None:
            continue
        block_timestamp_utc = pytz.timezone("UTC").localize(_event.block_timestamp)
        history.append(
            {
                "transaction_hash": _event.transaction_hash,
                "token_address": token_address,
                "locked_address": _event.locked_address,
                "target_address": _event.target_address,
                "amount": _event.amount,
                "block_timestamp": block_timestamp_utc.astimezone(local_tz).isoformat(),
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": request_query.offset,
                "limit": request_query.limit,
                "total": total,
            },
            "history": history,
        }
    )


# POST: /share/tokens/{token_address}/additional_issue
@router.post(
    "/tokens/{token_address}/additional_issue",
    operation_id="IssueAdditionalShare",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def issuer_additional_share(
    db: DBAsyncSession,
    request: Request,
    data: IbetShareAdditionalIssue,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Issue additional shares to an account.

    A successful response means the additional issuance is complete.
    The issuance may not appear immediately in history or position queries.

    Authentication accepts a valid EOA password or issuer auth token.
    The token must belong to the issuer and must not be failed or pending.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable while its initial update is pending.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a request header or body is invalid, or an encrypted EOA password cannot be decoded.
    - 503 `SendTransactionError` (code 2): the additional-issuance transaction could not be sent or reverted.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Send transaction
    try:
        await IbetShareContract(token_address).additional_issue(
            tx_params=AdditionalIssueParams(**data.model_dump()),
            tx_sender=issuer_address,
            tx_sender_key=private_key,
        )
    except SendTransactionError, ContractRevertError:
        raise SendTransactionError("failed to send transaction")

    return


# GET: /share/tokens/{token_address}/additional_issue/batch
@router.get(
    "/tokens/{token_address}/additional_issue/batch",
    operation_id="ListAllBatchAdditionalShareIssue",
    response_model=ListBatchIssueRedeemUploadResponse,
    responses=get_routers_responses(422),
)
async def list_all_batch_additional_share_issue(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    get_query: Annotated[ListAllAdditionalIssueUploadQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List accepted batch additional-issuance uploads for a share token.

    Results can be filtered by issuer and processing state, sorted by creation time, and paginated.
    Each returned record reports batch-level processing state, which does not indicate that every item has completed.

    Errors:
    - 422: a query parameter is invalid.
    """
    # Get a list of uploads
    stmt = select(BatchIssueRedeemUpload).where(
        and_(
            BatchIssueRedeemUpload.token_address == token_address,
            BatchIssueRedeemUpload.token_type == TokenType.IBET_SHARE,
            BatchIssueRedeemUpload.category == BatchIssueRedeemProcessingCategory.ISSUE,
        )
    )

    if issuer_address is not None:
        stmt = stmt.where(BatchIssueRedeemUpload.issuer_address == issuer_address)

    total = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchIssueRedeemUpload)
        .order_by(None)
    )

    if get_query.processed is not None:
        stmt = stmt.where(BatchIssueRedeemUpload.processed == get_query.processed)

    count = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchIssueRedeemUpload)
        .order_by(None)
    )

    # Sort
    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(BatchIssueRedeemUpload.created)
    else:  # DESC
        stmt = stmt.order_by(desc(BatchIssueRedeemUpload.created))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _upload_list: Sequence[BatchIssueRedeemUpload] = (await db.scalars(stmt)).all()

    uploads: list[dict[str, Any]] = []
    for _upload in _upload_list:
        if _upload.created is None:
            continue
        created_utc = pytz.timezone("UTC").localize(_upload.created)
        uploads.append(
            {
                "batch_id": _upload.upload_id,
                "issuer_address": _upload.issuer_address,
                "token_type": _upload.token_type,
                "token_address": _upload.token_address,
                "processed": _upload.processed,
                "created": created_utc.astimezone(local_tz).isoformat(),
            }
        )

    resp: dict[str, Any] = {
        "result_set": {
            "count": count,
            "offset": get_query.offset,
            "limit": get_query.limit,
            "total": total,
        },
        "uploads": uploads,
    }
    return json_response(resp)


# POST: /share/tokens/{token_address}/additional_issue/batch
@router.post(
    "/tokens/{token_address}/additional_issue/batch",
    operation_id="IssueAdditionalSharesInBatch",
    response_model=BatchIssueRedeemUploadIdResponse,
    responses=get_routers_responses(
        InvalidParameterError,
        AuthorizationError,
        404,
        422,
    ),
)
async def issue_additional_shares_in_batch(
    db: DBAsyncSession,
    request: Request,
    data: List[IbetShareAdditionalIssue],
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Accept additional-share issuances for queued processing.

    A successful response accepts the batch and returns its `batch_id`.
    Poll the batch-status endpoint with that ID to confirm batch and item completion.

    Authentication accepts a valid EOA password or issuer auth token.
    The list must contain at least one item, and the token must belong to the issuer and must not be failed or pending.

    Errors:
    - 400 `InvalidParameterError` (code 1): the list is empty or the token is temporarily unavailable.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a request header or body is invalid, or an encrypted EOA password cannot be decoded.
    """

    # Validate headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Validate params
    if len(data) < 1:
        raise InvalidParameterError("list length must be at least one")

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Check token status
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Generate upload_id
    upload_id = str(uuid.uuid4())

    # Add batch data
    _batch_upload = BatchIssueRedeemUpload()
    _batch_upload.upload_id = upload_id
    _batch_upload.issuer_address = issuer_address
    _batch_upload.token_type = TokenType.IBET_SHARE
    _batch_upload.token_address = token_address
    _batch_upload.category = BatchIssueRedeemProcessingCategory.ISSUE
    _batch_upload.processed = False
    db.add(_batch_upload)

    for _item in data:
        _batch_issue = BatchIssueRedeem()
        _batch_issue.upload_id = upload_id
        _batch_issue.account_address = _item.account_address
        _batch_issue.amount = _item.amount
        _batch_issue.status = 0
        db.add(_batch_issue)

    await db.commit()

    return json_response({"batch_id": upload_id})


# GET: /share/tokens/{token_address}/additional_issue/batch/{batch_id}
@router.get(
    "/tokens/{token_address}/additional_issue/batch/{batch_id}",
    operation_id="RetrieveBatchAdditionalShareIssueStatus",
    response_model=GetBatchIssueRedeemResponse,
    responses=get_routers_responses(404, 422),
)
async def retrieve_batch_additional_share_issue_status(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    batch_id: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
):
    """Retrieve the status of an accepted additional-share issuance batch.

    The response includes the batch creation time, batch-level state, and the processing status of each item.
    Personal information is included when it is available for the supplied issuer.

    Errors:
    - 404: no matching issuance batch exists for the token, issuer, and batch ID.
    - 422: a path or header parameter is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Upload Existence Check
    batch: Optional[BatchIssueRedeemUpload] = (
        await db.scalars(
            select(BatchIssueRedeemUpload)
            .where(
                and_(
                    BatchIssueRedeemUpload.upload_id == batch_id,
                    BatchIssueRedeemUpload.issuer_address == issuer_address,
                    BatchIssueRedeemUpload.token_type == TokenType.IBET_SHARE,
                    BatchIssueRedeemUpload.token_address == token_address,
                    BatchIssueRedeemUpload.category
                    == BatchIssueRedeemProcessingCategory.ISSUE,
                )
            )
            .limit(1)
        )
    ).first()
    if batch is None:
        raise HTTPException(status_code=404, detail="batch not found")

    # Get Batch Records
    record_list: Sequence[tuple[BatchIssueRedeem, IDXPersonalInfo | None]] = (
        (
            await db.execute(
                select(BatchIssueRedeem, IDXPersonalInfo)
                .outerjoin(
                    IDXPersonalInfo,
                    and_(
                        BatchIssueRedeem.account_address
                        == IDXPersonalInfo.account_address,
                        IDXPersonalInfo.issuer_address == issuer_address,
                    ),
                )
                .where(BatchIssueRedeem.upload_id == batch_id)
            )
        )
        .tuples()
        .all()
    )

    personal_info_default: dict[str, None] = {
        "key_manager": None,
        "name": None,
        "postal_code": None,
        "address": None,
        "email": None,
        "birth": None,
        "is_corporate": None,
        "tax_category": None,
    }

    return json_response(
        {
            "processed": batch.processed,
            "created": (
                batch.created.replace(tzinfo=UTC).astimezone(local_tz).isoformat()
                if batch.created is not None
                else None
            ),
            "results": [
                {
                    "account_address": record[0].account_address,
                    "amount": record[0].amount,
                    "status": record[0].status,
                    "personal_information": (
                        record[1].personal_info if record[1] else personal_info_default
                    ),
                }
                for record in record_list
            ],
        }
    )


# GET: /share/tokens/{token_address}/redeem
@router.get(
    "/tokens/{token_address}/redeem",
    operation_id="ListShareRedemptionHistory",
    response_model=IssueRedeemHistoryResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_share_redeem_history(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    get_query: Annotated[ListRedeemHistoryQuery, Query()],
):
    """List redemption events for an ibetShare token.

    Results support sorting and pagination.
    The token must exist, must not be failed, and must not be pending initial update processing.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable while its initial update is pending.
    - 404: no non-failed ibetShare token exists at `token_address`.
    - 422: a query parameter is invalid.
    """
    # Get token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get history record
    stmt = select(IDXIssueRedeem).where(
        and_(
            IDXIssueRedeem.event_type == IDXIssueRedeemEventType.REDEEM,
            IDXIssueRedeem.token_address == token_address,
        )
    )
    total = await db.scalar(
        stmt.with_only_columns(func.count()).select_from(IDXIssueRedeem).order_by(None)
    )
    count = total

    # Sort
    match get_query.sort_item:
        case IDXIssueRedeemSortItem.LOCKED_ADDRESS:
            sort_attr = IDXIssueRedeem.locked_address
        case IDXIssueRedeemSortItem.TARGET_ADDRESS:
            sort_attr = IDXIssueRedeem.target_address
        case IDXIssueRedeemSortItem.AMOUNT:
            sort_attr = IDXIssueRedeem.amount
        case _:
            sort_attr = IDXIssueRedeem.block_timestamp

    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
        if get_query.sort_item == IDXIssueRedeemSortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(IDXIssueRedeem.id)
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
        if get_query.sort_item == IDXIssueRedeemSortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(desc(IDXIssueRedeem.id))
    if get_query.sort_item != IDXIssueRedeemSortItem.BLOCK_TIMESTAMP:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(IDXIssueRedeem.block_timestamp))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _events: Sequence[IDXIssueRedeem] = (await db.scalars(stmt)).all()

    history: list[dict[str, Any]] = []
    for _event in _events:
        if _event.block_timestamp is None:
            continue
        block_timestamp_utc = pytz.timezone("UTC").localize(_event.block_timestamp)
        history.append(
            {
                "transaction_hash": _event.transaction_hash,
                "token_address": token_address,
                "locked_address": _event.locked_address,
                "target_address": _event.target_address,
                "amount": _event.amount,
                "block_timestamp": block_timestamp_utc.astimezone(local_tz).isoformat(),
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "history": history,
        }
    )


# POST: /share/tokens/{token_address}/redeem
@router.post(
    "/tokens/{token_address}/redeem",
    operation_id="RedeemShare",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def redeem_share(
    db: DBAsyncSession,
    request: Request,
    data: IbetShareRedeem,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Redeem shares from an account.

    A successful response means the redemption is complete.
    The redemption may not appear immediately in history or position queries.

    Authentication accepts a valid EOA password or issuer auth token.
    The token must belong to the issuer and must not be failed or pending.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable while its initial update is pending.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a request header or body is invalid, or an encrypted EOA password cannot be decoded.
    - 503 `SendTransactionError` (code 2): the redemption transaction could not be sent or reverted.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Send transaction
    try:
        await IbetShareContract(token_address).redeem(
            tx_params=RedeemParams(**data.model_dump()),
            tx_sender=issuer_address,
            tx_sender_key=private_key,
        )
    except SendTransactionError, ContractRevertError:
        raise SendTransactionError("failed to send transaction")

    return


# GET: /share/tokens/{token_address}/redeem/batch
@router.get(
    "/tokens/{token_address}/redeem/batch",
    operation_id="ListAllBatchShareRedemption",
    response_model=ListBatchIssueRedeemUploadResponseWithResult,
    responses=get_routers_responses(422),
)
async def list_all_batch_share_redemption(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    get_query: Annotated[ListAllRedeemUploadQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List accepted batch redemption uploads for a share token.

    Results can be filtered by issuer and processing state, sorted, and paginated.
    Each returned upload includes its item results.
    Personal information uses the issuer supplied in the header or, when omitted, the token's issuer.

    Errors:
    - 422: a query parameter is invalid.
    """
    # Get a list of uploads
    stmt = select(BatchIssueRedeemUpload).where(
        and_(
            BatchIssueRedeemUpload.token_address == token_address,
            BatchIssueRedeemUpload.token_type == TokenType.IBET_SHARE,
            BatchIssueRedeemUpload.category
            == BatchIssueRedeemProcessingCategory.REDEEM,
        )
    )

    if issuer_address is not None:
        stmt = stmt.where(BatchIssueRedeemUpload.issuer_address == issuer_address)

    total = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchIssueRedeemUpload)
        .order_by(None)
    )

    if get_query.processed is not None:
        stmt = stmt.where(BatchIssueRedeemUpload.processed == get_query.processed)

    count = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchIssueRedeemUpload)
        .order_by(None)
    )

    # Sort
    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(BatchIssueRedeemUpload.created)
    else:  # DESC
        stmt = stmt.order_by(desc(BatchIssueRedeemUpload.created))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _upload_list: Sequence[BatchIssueRedeemUpload] = (await db.scalars(stmt)).all()
    upload_ids = [_upload.upload_id for _upload in _upload_list]

    # Get issuer_address from token_address
    if issuer_address is None:
        _token: Token | None = (
            await db.scalars(
                select(Token)
                .options(defer(Token.abi))
                .where(Token.token_address == token_address)
                .limit(1)
            )
        ).first()
        if _token is not None:
            issuer_address = _token.issuer_address

    # Get Batch Records
    record_list: Sequence[tuple[BatchIssueRedeem, IDXPersonalInfo | None]] = []
    if upload_ids:
        record_list = (
            (
                await db.execute(
                    select(BatchIssueRedeem, Nullable(IDXPersonalInfo))
                    .outerjoin(
                        IDXPersonalInfo,
                        and_(
                            BatchIssueRedeem.account_address
                            == IDXPersonalInfo.account_address,
                            IDXPersonalInfo.issuer_address == issuer_address,
                        ),
                    )
                    .where(BatchIssueRedeem.upload_id.in_(upload_ids))
                )
            )
            .tuples()
            .all()
        )

    # Group records by upload_id
    record_list_by_upload_id: defaultdict[
        str, list[tuple[BatchIssueRedeem, IDXPersonalInfo | None]]
    ] = defaultdict(list)
    for record in record_list:
        record_list_by_upload_id[record[0].upload_id].append(record)

    personal_info_default: dict[str, None] = {
        "key_manager": None,
        "name": None,
        "postal_code": None,
        "address": None,
        "email": None,
        "birth": None,
        "is_corporate": None,
        "tax_category": None,
    }
    uploads: list[dict[str, Any]] = []
    for _upload in _upload_list:
        if _upload.created is None:
            continue
        created_utc = pytz.timezone("UTC").localize(_upload.created)
        results: list[dict[str, Any]] = [
            {
                "account_address": record[0].account_address,
                "amount": record[0].amount,
                "status": record[0].status,
                "personal_information": (
                    record[1].personal_info if record[1] else personal_info_default
                ),
            }
            for record in record_list_by_upload_id[_upload.upload_id]
        ]
        uploads.append(
            {
                "batch_id": _upload.upload_id,
                "issuer_address": _upload.issuer_address,
                "token_type": _upload.token_type,
                "token_address": _upload.token_address,
                "processed": _upload.processed,
                "created": created_utc.astimezone(local_tz).isoformat(),
                "results": results,
            }
        )

    resp: dict[str, Any] = {
        "result_set": {
            "count": count,
            "offset": get_query.offset,
            "limit": get_query.limit,
            "total": total,
        },
        "uploads": uploads,
    }
    return json_response(resp)


# POST: /share/tokens/{token_address}/redeem/batch
@router.post(
    "/tokens/{token_address}/redeem/batch",
    operation_id="RedeemSharesInBatch",
    response_model=BatchIssueRedeemUploadIdResponse,
    responses=get_routers_responses(
        InvalidParameterError,
        AuthorizationError,
        404,
        422,
    ),
)
async def redeem_shares_in_batch(
    db: DBAsyncSession,
    request: Request,
    data: List[IbetShareRedeem],
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Accept share redemptions for queued processing.

    A successful response accepts the batch and returns its `batch_id`.
    Poll the batch-status endpoint with that ID to confirm batch and item completion.

    Authentication accepts a valid EOA password or issuer auth token.
    The list must contain at least one item, and the token must belong to the issuer and must not be failed or pending.

    Errors:
    - 400 `InvalidParameterError` (code 1): the list is empty or the token is temporarily unavailable.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a request header or body is invalid, or an encrypted EOA password cannot be decoded.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Validate params
    if len(data) < 1:
        raise InvalidParameterError("list length must be at least one")

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Check token status
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Generate upload_id
    upload_id = str(uuid.uuid4())

    # Add batch data
    _batch_upload = BatchIssueRedeemUpload()
    _batch_upload.upload_id = upload_id
    _batch_upload.issuer_address = issuer_address
    _batch_upload.token_type = TokenType.IBET_SHARE
    _batch_upload.token_address = token_address
    _batch_upload.category = BatchIssueRedeemProcessingCategory.REDEEM
    _batch_upload.processed = False
    db.add(_batch_upload)

    for _item in data:
        _batch_issue = BatchIssueRedeem()
        _batch_issue.upload_id = upload_id
        _batch_issue.account_address = _item.account_address
        _batch_issue.amount = _item.amount
        _batch_issue.status = 0
        db.add(_batch_issue)

    await db.commit()

    return json_response({"batch_id": upload_id})


# GET: /share/tokens/{token_address}/redeem/batch/{batch_id}
@router.get(
    "/tokens/{token_address}/redeem/batch/{batch_id}",
    operation_id="RetrieveBatchShareRedemptionStatus",
    response_model=GetBatchIssueRedeemResponse,
    responses=get_routers_responses(404, 422),
)
async def retrieve_batch_redeem(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    batch_id: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
):
    """Retrieve the status of an accepted share-redemption batch.

    The response includes the batch creation time, batch-level state, and the processing status of each item.
    Personal information is included when it is available for the supplied issuer.

    Errors:
    - 404: no matching redemption batch exists for the token, issuer, and batch ID.
    - 422: a path or header parameter is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Upload Existence Check
    batch: Optional[BatchIssueRedeemUpload] = (
        await db.scalars(
            select(BatchIssueRedeemUpload)
            .where(
                and_(
                    BatchIssueRedeemUpload.upload_id == batch_id,
                    BatchIssueRedeemUpload.issuer_address == issuer_address,
                    BatchIssueRedeemUpload.token_type == TokenType.IBET_SHARE,
                    BatchIssueRedeemUpload.token_address == token_address,
                    BatchIssueRedeemUpload.category
                    == BatchIssueRedeemProcessingCategory.REDEEM,
                )
            )
            .limit(1)
        )
    ).first()
    if batch is None:
        raise HTTPException(status_code=404, detail="batch not found")

    # Get Batch Records
    record_list: Sequence[tuple[BatchIssueRedeem, IDXPersonalInfo | None]] = (
        (
            await db.execute(
                select(BatchIssueRedeem, IDXPersonalInfo)
                .outerjoin(
                    IDXPersonalInfo,
                    and_(
                        BatchIssueRedeem.account_address
                        == IDXPersonalInfo.account_address,
                        IDXPersonalInfo.issuer_address == issuer_address,
                    ),
                )
                .where(BatchIssueRedeem.upload_id == batch_id)
            )
        )
        .tuples()
        .all()
    )

    personal_info_default: dict[str, None] = {
        "key_manager": None,
        "name": None,
        "postal_code": None,
        "address": None,
        "email": None,
        "birth": None,
        "is_corporate": None,
        "tax_category": None,
    }

    return json_response(
        {
            "processed": batch.processed,
            "created": (
                batch.created.replace(tzinfo=UTC).astimezone(local_tz).isoformat()
                if batch.created is not None
                else None
            ),
            "results": [
                {
                    "account_address": record[0].account_address,
                    "amount": record[0].amount,
                    "status": record[0].status,
                    "personal_information": (
                        record[1].personal_info if record[1] else personal_info_default
                    ),
                }
                for record in record_list
            ],
        }
    )


# GET: /share/tokens/{token_address}/scheduled_events
@router.get(
    "/tokens/{token_address}/scheduled_events",
    operation_id="ListAllScheduledShareTokenUpdateEvents",
    response_model=List[ScheduledEventResponse],
    responses=get_routers_responses(422),
)
async def list_all_scheduled_share_token_update_events(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List scheduled update events for an ibetShare token.

    Events are returned in ID order with scheduling, status, and creation details.
    The optional `issuer-address` header restricts results to one issuer.
    The endpoint may return an empty list when the token does not exist.

    Errors:
    - 422: a path parameter is invalid.
    """

    if issuer_address is None:
        _token_events: Sequence[ScheduledEvents] = (
            await db.scalars(
                select(ScheduledEvents)
                .where(
                    and_(
                        ScheduledEvents.token_type == TokenType.IBET_SHARE,
                        ScheduledEvents.token_address == token_address,
                    )
                )
                .order_by(ScheduledEvents.id)
            )
        ).all()
    else:
        _token_events: Sequence[ScheduledEvents] = (
            await db.scalars(
                select(ScheduledEvents)
                .where(
                    and_(
                        ScheduledEvents.token_type == TokenType.IBET_SHARE,
                        ScheduledEvents.issuer_address == issuer_address,
                        ScheduledEvents.token_address == token_address,
                    )
                )
                .order_by(ScheduledEvents.id)
            )
        ).all()

    token_events: list[dict[str, Any]] = []
    for _token_event in _token_events:
        assert _token_event.created is not None
        scheduled_datetime_utc = pytz.timezone("UTC").localize(
            _token_event.scheduled_datetime
        )
        created_utc = pytz.timezone("UTC").localize(_token_event.created)
        token_events.append(
            {
                "scheduled_event_id": _token_event.event_id,
                "token_address": token_address,
                "token_type": TokenType.IBET_SHARE,
                "scheduled_datetime": scheduled_datetime_utc.astimezone(
                    local_tz
                ).isoformat(),
                "event_type": _token_event.event_type,
                "status": _token_event.status,
                "data": _token_event.data,
                "created": created_utc.astimezone(local_tz).isoformat(),
                "is_soft_deleted": _token_event.is_soft_deleted,
            }
        )
    return json_response(token_events)


# POST: /share/tokens/{token_address}/scheduled_events
@router.post(
    "/tokens/{token_address}/scheduled_events",
    operation_id="ScheduleShareTokenUpdateEvent",
    response_model=ScheduledEventIdResponse,
    responses=get_routers_responses(
        InvalidParameterError,
        OperationNotSupportedVersionError,
        AuthorizationError,
        404,
        422,
    ),
)
async def schedule_share_token_update_event(
    db: DBAsyncSession,
    request: Request,
    event_data: IbetShareScheduledUpdate,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Schedule one ibetShare token update for later execution.

    A successful response accepts the update and returns its `scheduled_event_id`.
    Poll the scheduled-event endpoint with that ID to confirm execution.

    Authentication accepts a valid EOA password or issuer auth token.
    The token must belong to the authenticated issuer and must be ready for operation.
    Tokens older than version 24.6 cannot schedule changes to personal-information requirements.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable while its initial update is pending.
    - 400 `OperationNotSupportedVersionError` (code 6): the requested update is unsupported by the token's contract version.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a request header or body is invalid, or an encrypted EOA password cannot be decoded.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the token is issued by the issuer
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Verify that the token version supports the operation
    if _token.version < TokenVersion.V_24_06:
        if event_data.data.require_personal_info_registered is not None:
            raise OperationNotSupportedVersionError(
                f"the operation is not supported in {_token.version}"
            )

    # Register an event
    _scheduled_event = ScheduledEvents()
    _scheduled_event.event_id = str(uuid.uuid4())
    _scheduled_event.issuer_address = issuer_address
    _scheduled_event.token_address = token_address
    _scheduled_event.token_type = TokenType.IBET_SHARE
    _scheduled_event.scheduled_datetime = event_data.scheduled_datetime.astimezone(
        UTC
    ).replace(tzinfo=None)
    _scheduled_event.event_type = event_data.event_type
    _scheduled_event.data = event_data.data.model_dump()
    _scheduled_event.status = ScheduledEventStatus.PROCESSING
    db.add(_scheduled_event)

    await db.commit()

    return json_response({"scheduled_event_id": _scheduled_event.event_id})


# POST: /share/tokens/{token_address}/scheduled_events/batch
@router.post(
    "/tokens/{token_address}/scheduled_events/batch",
    operation_id="ScheduleShareTokenUpdateEventsInBatch",
    response_model=ScheduledEventIdListResponse,
    responses=get_routers_responses(
        InvalidParameterError,
        OperationNotSupportedVersionError,
        AuthorizationError,
        404,
        422,
    ),
)
async def schedule_share_token_update_events_in_batch(
    db: DBAsyncSession,
    request: Request,
    event_data_list: list[IbetShareScheduledUpdate],
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Schedule multiple ibetShare token updates for later execution.

    A successful response accepts every update and returns its corresponding `scheduled_event_id`.
    Poll the scheduled-event endpoint with each ID to confirm execution.

    Every event must target a ready token owned by the authenticated issuer.
    Tokens older than version 24.6 cannot schedule changes to personal-information requirements.
    Authentication accepts a valid EOA password or issuer auth token.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable while its initial update is pending.
    - 400 `OperationNotSupportedVersionError` (code 6): an update is unsupported by the token's contract version.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a request header or body is invalid, or an encrypted EOA password cannot be decoded.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the token is issued by the issuer
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    _event_id_list: list[str] = []
    for event_data in event_data_list:
        # Verify that the token version supports the operation
        if _token.version < TokenVersion.V_24_06:
            if event_data.data.require_personal_info_registered is not None:
                raise OperationNotSupportedVersionError(
                    f"the operation is not supported in {_token.version}"
                )

        # Register an event
        _event_id = str(uuid.uuid4())
        _scheduled_event = ScheduledEvents()
        _scheduled_event.event_id = _event_id
        _scheduled_event.issuer_address = issuer_address
        _scheduled_event.token_address = token_address
        _scheduled_event.token_type = TokenType.IBET_SHARE
        _scheduled_event.scheduled_datetime = event_data.scheduled_datetime.astimezone(
            UTC
        ).replace(tzinfo=None)
        _scheduled_event.event_type = event_data.event_type
        _scheduled_event.data = event_data.data.model_dump()
        _scheduled_event.status = ScheduledEventStatus.PROCESSING
        db.add(_scheduled_event)

        _event_id_list.append(_event_id)

    await db.commit()

    return json_response({"scheduled_event_id_list": _event_id_list})


# GET: /share/tokens/{token_address}/scheduled_events/{scheduled_event_id}
@router.get(
    "/tokens/{token_address}/scheduled_events/{scheduled_event_id}",
    operation_id="RetrieveScheduledShareTokenUpdateEvent",
    response_model=ScheduledEventResponse,
    responses=get_routers_responses(404),
)
async def retrieve_scheduled_share_token_update_event(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    scheduled_event_id: Annotated[str, Path()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """Retrieve a scheduled ibetShare token update event.

    The response includes the update payload, processing status, deletion state, and ISO 8601 timestamps.
    The optional `issuer-address` header narrows the lookup to that issuer.

    Errors:
    - 404: no matching scheduled event exists for the token, event ID, and optional issuer.
    """

    if issuer_address is None:
        _token_event: ScheduledEvents | None = (
            await db.scalars(
                select(ScheduledEvents)
                .where(
                    and_(
                        ScheduledEvents.token_type == TokenType.IBET_SHARE,
                        ScheduledEvents.event_id == scheduled_event_id,
                        ScheduledEvents.token_address == token_address,
                    )
                )
                .limit(1)
            )
        ).first()
    else:
        _token_event: ScheduledEvents | None = (
            await db.scalars(
                select(ScheduledEvents)
                .where(
                    and_(
                        ScheduledEvents.token_type == TokenType.IBET_SHARE,
                        ScheduledEvents.event_id == scheduled_event_id,
                        ScheduledEvents.issuer_address == issuer_address,
                        ScheduledEvents.token_address == token_address,
                    )
                )
                .limit(1)
            )
        ).first()
    if _token_event is None:
        raise HTTPException(status_code=404, detail="event not found")

    assert _token_event.created is not None
    scheduled_datetime_utc = pytz.timezone("UTC").localize(
        _token_event.scheduled_datetime
    )
    created_utc = pytz.timezone("UTC").localize(_token_event.created)
    return json_response(
        {
            "scheduled_event_id": _token_event.event_id,
            "token_address": token_address,
            "token_type": TokenType.IBET_SHARE,
            "scheduled_datetime": scheduled_datetime_utc.astimezone(
                local_tz
            ).isoformat(),
            "event_type": _token_event.event_type,
            "status": _token_event.status,
            "data": _token_event.data,
            "created": created_utc.astimezone(local_tz).isoformat(),
            "is_soft_deleted": _token_event.is_soft_deleted,
        }
    )


# DELETE: /share/tokens/{token_address}/scheduled_events/{scheduled_event_id}
@router.delete(
    "/tokens/{token_address}/scheduled_events/{scheduled_event_id}",
    operation_id="DeleteScheduledShareTokenUpdateEvent",
    response_model=ScheduledEventResponse,
    responses=get_routers_responses(AuthorizationError, 404, 422),
)
async def delete_scheduled_share_token_update_event(
    db: DBAsyncSession,
    request: Request,
    delete_param: Annotated[DeleteScheduledEventQuery, Query()],
    token_address: Annotated[str, Path()],
    scheduled_event_id: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Delete a scheduled ibetShare token update event.

    The event must belong to the authenticated issuer and token.
    Hard deletion removes the event, while soft deletion retains it with a deleted state.

    Authentication accepts a valid EOA password or issuer auth token.

    Errors:
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching scheduled event exists.
    - 422: a request header or query parameter is invalid, or an encrypted EOA password cannot be decoded.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Delete an event
    _token_event: ScheduledEvents | None = (
        await db.scalars(
            select(ScheduledEvents)
            .where(
                and_(
                    ScheduledEvents.token_type == TokenType.IBET_SHARE,
                    ScheduledEvents.event_id == scheduled_event_id,
                    ScheduledEvents.issuer_address == issuer_address,
                    ScheduledEvents.token_address == token_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _token_event is None:
        raise HTTPException(status_code=404, detail="event not found")

    assert _token_event.created is not None
    scheduled_datetime_utc = pytz.timezone("UTC").localize(
        _token_event.scheduled_datetime
    )
    created_utc = pytz.timezone("UTC").localize(_token_event.created)
    rtn = {
        "scheduled_event_id": _token_event.event_id,
        "token_address": token_address,
        "token_type": TokenType.IBET_SHARE,
        "scheduled_datetime": scheduled_datetime_utc.astimezone(local_tz).isoformat(),
        "event_type": _token_event.event_type,
        "status": _token_event.status,
        "data": _token_event.data,
        "created": created_utc.astimezone(local_tz).isoformat(),
        "is_soft_deleted": delete_param.soft_delete,
    }

    if delete_param.soft_delete is True:
        _token_event.is_soft_deleted = True
        await db.merge(_token_event)
    else:
        await db.delete(_token_event)

    await db.commit()

    return json_response(rtn)


# GET: /share/tokens/{token_address}/holders
@router.get(
    "/tokens/{token_address}/holders",
    operation_id="ListAllShareTokenHolders",
    response_model=HoldersResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_all_share_token_holders(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    get_query: Annotated[ListAllHoldersQuery, Query()],
    issuer_address: Annotated[str, Header()],
):
    """List paginated ibetShare holder positions and associated information.

    Each result includes transferable, pending, exchange, committed, locked, and total balances.
    It supports personal-information, balance, former-holder, sorting, and pagination filters.

    The issuer and token must exist and the token must be ready for operation.

    Errors:
    - 400 `InvalidParameterError` (code 1): the issuer does not exist or the token is temporarily unavailable.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a header or query parameter is invalid.
    """
    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Check issuer existence
    _account = (
        await db.scalars(
            select(Account).where(Account.issuer_address == issuer_address).limit(1)
        )
    ).first()
    if _account is None:
        raise InvalidParameterError("issuer does not exist")

    # Check token existence
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Base query
    locked_value = func.sum(IDXLockedPosition.value)
    total_balance = (
        coalesce(IDXPosition.balance, 0)
        + coalesce(IDXPosition.pending_transfer, 0)
        + coalesce(locked_value, 0)
        + coalesce(IDXPosition.exchange_balance, 0)
        + coalesce(IDXPosition.exchange_commitment, 0)
    )
    stmt = (
        select(
            IDXPosition,
            Nullable(locked_value),
            Nullable(IDXPersonalInfo),
            Nullable(TokenHolderExtraInfo),
            Nullable(func.max(IDXLockedPosition.modified)),
        )
        .outerjoin(
            IDXLockedPosition,
            and_(
                IDXLockedPosition.token_address == IDXPosition.token_address,
                IDXLockedPosition.account_address == IDXPosition.account_address,
            ),
        )
        .outerjoin(
            IDXPersonalInfo,
            and_(
                IDXPersonalInfo.issuer_address == issuer_address,
                IDXPersonalInfo.account_address == IDXPosition.account_address,
            ),
        )
        .outerjoin(
            TokenHolderExtraInfo,
            and_(
                TokenHolderExtraInfo.token_address == IDXPosition.token_address,
                TokenHolderExtraInfo.account_address == IDXPosition.account_address,
            ),
        )
        .where(IDXPosition.token_address == token_address)
        .group_by(
            IDXPosition.token_address,
            IDXPosition.account_address,
            IDXPersonalInfo.issuer_address,
            IDXPersonalInfo.account_address,
            TokenHolderExtraInfo.token_address,
            TokenHolderExtraInfo.account_address,
            IDXLockedPosition.token_address,
            IDXLockedPosition.account_address,
        )
    )
    match get_query.key_manager_type:
        case KeyManagerType.SELF:
            stmt = stmt.where(
                IDXPersonalInfo._personal_info["key_manager"].as_string() == "SELF"  # type: ignore
            )
        case KeyManagerType.OTHERS:
            stmt = stmt.where(
                IDXPersonalInfo._personal_info["key_manager"].as_string() != "SELF"  # type: ignore
            )
        case _:
            pass

    total = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # Apply filters
    if not get_query.include_former_holder:
        stmt = stmt.where(
            or_(
                IDXPosition.balance != 0,
                IDXPosition.exchange_balance != 0,
                IDXPosition.pending_transfer != 0,
                IDXPosition.exchange_commitment != 0,
                IDXLockedPosition.value != 0,
            )
        )

    if get_query.balance is not None and get_query.balance_operator is not None:
        match get_query.balance_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.where(IDXPosition.balance == get_query.balance)
            case ValueOperator.GTE:
                stmt = stmt.where(IDXPosition.balance >= get_query.balance)
            case ValueOperator.LTE:
                stmt = stmt.where(IDXPosition.balance <= get_query.balance)

    if (
        get_query.pending_transfer is not None
        and get_query.pending_transfer_operator is not None
    ):
        match get_query.pending_transfer_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.where(
                    IDXPosition.pending_transfer == get_query.pending_transfer
                )
            case ValueOperator.GTE:
                stmt = stmt.where(
                    IDXPosition.pending_transfer >= get_query.pending_transfer
                )
            case ValueOperator.LTE:
                stmt = stmt.where(
                    IDXPosition.pending_transfer <= get_query.pending_transfer
                )

    if get_query.locked is not None and get_query.locked_operator is not None:
        match get_query.locked_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.having(coalesce(locked_value, 0) == get_query.locked)
            case ValueOperator.GTE:
                stmt = stmt.having(coalesce(locked_value, 0) >= get_query.locked)
            case ValueOperator.LTE:
                stmt = stmt.having(coalesce(locked_value, 0) <= get_query.locked)

    if (
        get_query.balance_and_pending_transfer is not None
        and get_query.balance_and_pending_transfer_operator is not None
    ):
        match get_query.balance_and_pending_transfer_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.where(
                    IDXPosition.balance + IDXPosition.pending_transfer
                    == get_query.balance_and_pending_transfer
                )
            case ValueOperator.GTE:
                stmt = stmt.where(
                    IDXPosition.balance + IDXPosition.pending_transfer
                    >= get_query.balance_and_pending_transfer
                )
            case ValueOperator.LTE:
                stmt = stmt.where(
                    IDXPosition.balance + IDXPosition.pending_transfer
                    <= get_query.balance_and_pending_transfer
                )

    if (
        get_query.total_balance is not None
        and get_query.total_balance_operator is not None
    ):
        match get_query.total_balance_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.having(total_balance == get_query.total_balance)
            case ValueOperator.GTE:
                stmt = stmt.having(total_balance >= get_query.total_balance)
            case ValueOperator.LTE:
                stmt = stmt.having(total_balance <= get_query.total_balance)

    if get_query.account_address is not None:
        stmt = stmt.where(
            IDXPosition.account_address.like("%" + get_query.account_address + "%")
        )

    if get_query.holder_name is not None:
        stmt = stmt.where(
            IDXPersonalInfo._personal_info["name"]  # type: ignore
            .as_string()
            .like("%" + get_query.holder_name + "%")
        )

    if get_query.key_manager is not None:
        stmt = stmt.where(
            IDXPersonalInfo._personal_info["key_manager"]  # type: ignore
            .as_string()
            .like("%" + get_query.key_manager + "%")
        )

    count = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # Sort
    match get_query.sort_item:
        case ListAllHoldersSortItem.holder_name:
            sort_attr = IDXPersonalInfo._personal_info["name"].as_string()  # type: ignore
        case ListAllHoldersSortItem.key_manager:
            sort_attr = IDXPersonalInfo._personal_info["key_manager"].as_string()  # type: ignore
        case ListAllHoldersSortItem.total_balance:
            sort_attr = total_balance
        case ListAllHoldersSortItem.locked:
            sort_attr = locked_value
        case ListAllHoldersSortItem.balance_and_pending_transfer:
            sort_attr = IDXPosition.balance + IDXPosition.pending_transfer
        case ListAllHoldersSortItem.account_address:
            sort_attr = IDXPosition.account_address
        case ListAllHoldersSortItem.balance:
            sort_attr = IDXPosition.balance
        case ListAllHoldersSortItem.pending_transfer:
            sort_attr = IDXPosition.pending_transfer
        case _:
            sort_attr = IDXPosition.created

    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(asc(sort_attr))
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
    if get_query.sort_item != ListAllHoldersSortItem.created:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(asc(IDXPosition.created))
    stmt = stmt.order_by(asc(IDXPosition.modified))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _holders: Sequence[
        tuple[
            IDXPosition,
            int | None,
            IDXPersonalInfo | None,
            TokenHolderExtraInfo | None,
            datetime | None,
        ]
    ] = (await db.execute(stmt)).tuples().all()

    personal_info_default: dict[str, None] = {
        "key_manager": None,
        "name": None,
        "postal_code": None,
        "address": None,
        "email": None,
        "birth": None,
        "is_corporate": None,
        "tax_category": None,
    }

    holders: list[dict[str, Any]] = []
    for (
        _position,
        _locked,
        _personal_info,
        _holder_extra_info,
        _lock_event_latest_created,
    ) in _holders:
        personal_info = (
            _personal_info.personal_info
            if _personal_info is not None
            else personal_info_default
        )
        lock_event_latest_created = _lock_event_latest_created
        if lock_event_latest_created is None:
            modified = _position.modified
        else:
            if _position.modified is None:
                modified = lock_event_latest_created
            elif _position.modified > lock_event_latest_created:
                modified = _position.modified
            else:
                modified = lock_event_latest_created

        holders.append(
            {
                "account_address": _position.account_address,
                "personal_information": personal_info,
                "holder_extra_info": _holder_extra_info.extra_info()
                if _holder_extra_info is not None
                else TokenHolderExtraInfo.default_extra_info,
                "balance": _position.balance or 0,
                "exchange_balance": _position.exchange_balance or 0,
                "exchange_commitment": _position.exchange_commitment or 0,
                "pending_transfer": _position.pending_transfer or 0,
                "locked": _locked if _locked is not None else 0,
                "total_balance": (
                    (_position.balance or 0)
                    + (_position.pending_transfer or 0)
                    + (_locked if _locked is not None else 0)
                    + (_position.exchange_balance or 0)
                    + (_position.exchange_commitment or 0)
                ),
                "modified": modified,
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "total": total,
                "limit": get_query.limit,
                "offset": get_query.offset,
            },
            "holders": holders,
        }
    )


# GET: /share/tokens/{token_address}/holders/count
@router.get(
    "/tokens/{token_address}/holders/count",
    operation_id="CountShareTokenHolders",
    response_model=HolderCountResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def count_share_token_holders(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
):
    """Count current ibetShare token holders.

    The count includes accounts with a nonzero balance, exchange balance, pending transfer, exchange commitment, or locked amount.
    Former holders with only zero values are excluded.

    The issuer and token must exist and the token must be ready for operation.

    Errors:
    - 400 `InvalidParameterError` (code 1): the issuer does not exist or the token is temporarily unavailable.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: the issuer address header is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Get Account
    _account = (
        await db.scalars(
            select(Account).where(Account.issuer_address == issuer_address).limit(1)
        )
    ).first()
    if _account is None:
        raise InvalidParameterError("issuer does not exist")

    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get Holders
    stmt = (
        select(IDXPosition, func.sum(IDXLockedPosition.value))
        .outerjoin(
            IDXLockedPosition,
            and_(
                IDXLockedPosition.token_address == IDXPosition.token_address,
                IDXLockedPosition.account_address == IDXPosition.account_address,
            ),
        )
        .where(
            and_(
                IDXPosition.token_address == token_address,
                or_(
                    IDXPosition.balance != 0,
                    IDXPosition.exchange_balance != 0,
                    IDXPosition.pending_transfer != 0,
                    IDXPosition.exchange_commitment != 0,
                    IDXLockedPosition.value != 0,
                ),
            )
        )
        .group_by(
            IDXPosition.token_address,
            IDXPosition.account_address,
            IDXLockedPosition.token_address,
            IDXLockedPosition.account_address,
        )
    )
    _count = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    return json_response({"count": _count})


# GET: /share/tokens/{token_address}/holders/{account_address}
@router.get(
    "/tokens/{token_address}/holders/{account_address}",
    operation_id="RetrieveShareTokenHolder",
    response_model=HolderResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def retrieve_share_token_holder(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    account_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
):
    """Retrieve one account's ibetShare position and holder metadata.

    The response includes balances, locked value, issuer personal information, and token-holder extra information.
    An account without a position is returned with zero balances and default holder metadata.

    The issuer and token must exist and the token must be ready for operation.

    Errors:
    - 400 `InvalidParameterError` (code 1): the issuer does not exist or the token is temporarily unavailable.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a path or header parameter is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Get Issuer
    _account = (
        await db.scalars(
            select(Account).where(Account.issuer_address == issuer_address).limit(1)
        )
    ).first()
    if _account is None:
        raise InvalidParameterError("issuer does not exist")

    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get Holders
    _holder: tuple[IDXPosition, int | None, datetime | None] | None = (
        (
            await db.execute(
                select(
                    IDXPosition,
                    Nullable(func.sum(IDXLockedPosition.value)),
                    Nullable(func.max(IDXLockedPosition.modified)),
                )
                .outerjoin(
                    IDXLockedPosition,
                    and_(
                        IDXLockedPosition.token_address == IDXPosition.token_address,
                        IDXLockedPosition.account_address
                        == IDXPosition.account_address,
                    ),
                )
                .where(
                    and_(
                        IDXPosition.token_address == token_address,
                        IDXPosition.account_address == account_address,
                    )
                )
                .group_by(
                    IDXPosition.token_address,
                    IDXPosition.account_address,
                    IDXLockedPosition.token_address,
                    IDXLockedPosition.account_address,
                )
                .limit(1)
            )
        )
        .tuples()
        .first()
    )

    if _holder is None:
        balance = 0
        exchange_balance = 0
        exchange_commitment = 0
        pending_transfer = 0
        locked = 0
        modified = None
    else:
        balance = _holder[0].balance
        exchange_balance = _holder[0].exchange_balance
        exchange_commitment = _holder[0].exchange_commitment
        pending_transfer = _holder[0].pending_transfer
        locked = _holder[1] if _holder[1] is not None else 0

        holder_lock_modified = _holder[2]
        if holder_lock_modified is None:
            modified = _holder[0].modified
        else:
            if _holder[0].modified is None:
                modified = holder_lock_modified
            elif _holder[0].modified > holder_lock_modified:
                modified = _holder[0].modified
            else:
                modified = holder_lock_modified

    # Get personal information
    personal_info_default: dict[str, None] = {
        "key_manager": None,
        "name": None,
        "postal_code": None,
        "address": None,
        "email": None,
        "birth": None,
        "is_corporate": None,
        "tax_category": None,
    }
    _personal_info_record: IDXPersonalInfo | None = (
        await db.scalars(
            select(IDXPersonalInfo)
            .where(
                and_(
                    IDXPersonalInfo.account_address == account_address,
                    IDXPersonalInfo.issuer_address == issuer_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _personal_info_record is None:
        _personal_info = personal_info_default
    else:
        _personal_info = _personal_info_record.personal_info

    # Get holder's extra information
    _holder_extra_info: TokenHolderExtraInfo | None = (
        await db.scalars(
            select(TokenHolderExtraInfo)
            .where(
                and_(
                    TokenHolderExtraInfo.token_address == token_address,
                    TokenHolderExtraInfo.account_address == account_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _holder_extra_info is None:
        holder_extra_info = TokenHolderExtraInfo.default_extra_info
    else:
        holder_extra_info = _holder_extra_info.extra_info()

    holder = {
        "account_address": account_address,
        "personal_information": _personal_info,
        "holder_extra_info": holder_extra_info,
        "balance": balance or 0,
        "exchange_balance": exchange_balance or 0,
        "exchange_commitment": exchange_commitment or 0,
        "pending_transfer": pending_transfer or 0,
        "locked": locked,
        "total_balance": (
            (balance or 0)
            + (pending_transfer or 0)
            + locked
            + (exchange_balance or 0)
            + (exchange_commitment or 0)
        ),
        "modified": modified,
    }

    return json_response(holder)


# POST: /share/tokens/{token_address}/holders/{account_address}/holder_extra_info
@router.post(
    "/tokens/{token_address}/holders/{account_address}/holder_extra_info",
    operation_id="RegisterShareTokenHolderExtraInfo",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        AuthorizationError,
        404,
        422,
    ),
)
async def register_share_token_holder_extra_info(
    db: DBAsyncSession,
    request: Request,
    extra_info: RegisterHolderExtraInfoRequest,
    token_address: Annotated[str, Path()],
    account_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Register token-holder extra identifiers.

    A successful response replaces any existing extra identifiers for the same token and account.
    Personal information is unaffected.

    Authentication accepts a valid EOA password or issuer auth token.
    The token must belong to the authenticated issuer and must be ready for operation.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable while its initial update is pending.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a path, header, or body parameter is invalid, or an encrypted EOA password cannot be decoded.
    """
    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the token is issued by the issuer_address
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Insert/Update token holder's extra information
    # NOTE: Overwrite if a same record already exists.
    _holder_extra_info = TokenHolderExtraInfo()
    _holder_extra_info.token_address = token_address
    _holder_extra_info.account_address = account_address
    _holder_extra_info.external_id1_type = extra_info.external_id1_type
    _holder_extra_info.external_id1 = extra_info.external_id1
    _holder_extra_info.external_id2_type = extra_info.external_id2_type
    _holder_extra_info.external_id2 = extra_info.external_id2
    _holder_extra_info.external_id3_type = extra_info.external_id3_type
    _holder_extra_info.external_id3 = extra_info.external_id3
    await db.merge(_holder_extra_info)
    await db.commit()

    return


# POST: /share/tokens/{token_address}/personal_info
@router.post(
    "/tokens/{token_address}/personal_info",
    operation_id="RegisterShareTokenHolderPersonalInfo",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        PersonalInfoExceedsSizeLimit,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def register_share_token_holder_personal_info(
    db: DBAsyncSession,
    request: Request,
    personal_info: RegisterPersonalInfoRequest,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Register personal information for one ibetShare holder.

    A successful response means the registration request has completed.
    The new information may not appear immediately in holder, history, or transfer-approval queries.

    Authentication accepts a valid EOA password or issuer auth token.
    The token must belong to the authenticated issuer and must be ready for operation.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable.
    - 400 `PersonalInfoExceedsSizeLimit` (code 11): personal information exceeds the configured message-size limit.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a path, header, or body parameter is invalid, or an encrypted EOA password cannot be decoded.
    - 503 `SendTransactionError` (code 2): the registration could not be sent or reverted.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    issuer_account, _ = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the token is issued by the issuer_address
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Register Personal Info
    input_personal_info = personal_info.model_dump(
        include={
            "key_manager",
            "name",
            "postal_code",
            "address",
            "email",
            "birth",
            "is_corporate",
            "tax_category",
        }
    )
    if personal_info.data_source == PersonalInfoDataSource.OFF_CHAIN:
        # Add off-chain personal info
        _off_personal_info = IDXPersonalInfo()
        _off_personal_info.issuer_address = issuer_address
        _off_personal_info.account_address = personal_info.account_address
        _off_personal_info.personal_info = input_personal_info
        _off_personal_info.data_source = PersonalInfoDataSourceEnum.OFF_CHAIN
        await db.merge(_off_personal_info)
        # Add personal info history
        _personal_info_history = IDXPersonalInfoHistory()
        _personal_info_history.issuer_address = issuer_address
        _personal_info_history.account_address = personal_info.account_address
        _personal_info_history.event_type = PersonalInfoEventType.REGISTER
        _personal_info_history.personal_info = input_personal_info
        db.add(_personal_info_history)
        await db.commit()
    else:
        # Check the length of personal info content
        if (
            len(json.dumps(input_personal_info).encode("utf-8"))
            > config.PERSONAL_INFO_MESSAGE_SIZE_LIMIT
        ):
            raise PersonalInfoExceedsSizeLimit

        token_contract = await IbetShareContract(token_address).get()
        try:
            personal_info_contract = PersonalInfoContract(
                logger=LOG,
                issuer=issuer_account,
                contract_address=token_contract.personal_info_contract_address,
            )
            await personal_info_contract.register_info(
                account_address=personal_info.account_address,
                data=input_personal_info,
                default_value=None,
            )
        except SendTransactionError, ContractRevertError:
            raise SendTransactionError("failed to register personal information")

    return


# GET: /share/tokens/{token_address}/personal_info/batch
@router.get(
    "/tokens/{token_address}/personal_info/batch",
    operation_id="ListAllShareTokenBatchPersonalInfoRegistration",
    response_model=ListBatchRegisterPersonalInfoUploadResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_all_share_token_batch_personal_info_registration(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    get_query: Annotated[ListAllPersonalInfoBatchRegistrationUploadQuery, Query()],
):
    """List personal-information registration batches for an issuer.

    Results can be filtered by status, sorted by creation time, and paginated.
    A ready share token owned by the supplied issuer is required.
    Results are scoped to the issuer rather than the token address.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a path, header, or query parameter is invalid.
    """
    # Verify that the token is issued by the issuer_address
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get a list of uploads
    stmt = select(BatchRegisterPersonalInfoUpload).where(
        BatchRegisterPersonalInfoUpload.issuer_address == issuer_address
    )

    total = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchRegisterPersonalInfoUpload)
        .order_by(None)
    )

    if get_query.status is not None:
        stmt = stmt.where(BatchRegisterPersonalInfoUpload.status == get_query.status)

    count = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchRegisterPersonalInfoUpload)
        .order_by(None)
    )

    # Sort
    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(BatchRegisterPersonalInfoUpload.created)
    else:  # DESC
        stmt = stmt.order_by(desc(BatchRegisterPersonalInfoUpload.created))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _upload_list: Sequence[BatchRegisterPersonalInfoUpload] = (
        await db.scalars(stmt)
    ).all()

    uploads: list[dict[str, Any]] = []
    for _upload in _upload_list:
        if _upload.created is None:
            continue
        created_utc = pytz.timezone("UTC").localize(_upload.created)
        uploads.append(
            {
                "batch_id": _upload.upload_id,
                "status": _upload.status,
                "created": created_utc.astimezone(local_tz).isoformat(),
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "uploads": uploads,
        }
    )


# POST: /share/tokens/{token_address}/personal_info/batch
@router.post(
    "/tokens/{token_address}/personal_info/batch",
    operation_id="InitiateShareTokenBatchPersonalInfoRegistration",
    response_model=BatchRegisterPersonalInfoUploadResponse,
    responses=get_routers_responses(
        InvalidParameterError,
        BatchPersonalInfoRegistrationValidationError,
        AuthorizationError,
        404,
        422,
    ),
)
async def initiate_share_token_batch_personal_info_registration(
    db: DBAsyncSession,
    request: Request,
    personal_info_list: List[RegisterPersonalInfoRequest],
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Accept personal-information records for queued batch registration.

    A successful response accepts the batch and returns its `batch_id`.
    Poll the batch-status endpoint with that ID to confirm batch and per-account completion.

    Authentication accepts a valid EOA password or issuer auth token.
    The list must be nonempty, and the token must belong to the authenticated issuer and be ready for operation.
    A rejected batch is not accepted for processing.

    Errors:
    - 400 `InvalidParameterError` (code 1): the list is empty or the token is temporarily unavailable.
    - 400 `BatchPersonalInfoRegistrationValidationError` (code 12): one or more records exceed the configured size limit, with each offending row identified in the error detail.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a path, header, or body parameter is invalid, or an encrypted EOA password cannot be decoded.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the token is issued by the issuer_address
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")
    if len(personal_info_list) == 0:
        raise InvalidParameterError("personal information list must not be empty")

    batch_id = str(uuid.uuid4())
    batch = BatchRegisterPersonalInfoUpload()
    batch.upload_id = batch_id
    batch.issuer_address = issuer_address
    batch.token_address = token_address
    batch.status = BatchRegisterPersonalInfoUploadStatus.PENDING
    db.add(batch)

    errs: list[RecordErrorDetail] = []
    bulk_register_record_list: list[BatchRegisterPersonalInfo] = []

    for i, personal_info in enumerate(personal_info_list):
        bulk_register_record = BatchRegisterPersonalInfo()
        bulk_register_record.upload_id = batch_id
        bulk_register_record.token_address = token_address
        bulk_register_record.account_address = personal_info.account_address
        bulk_register_record.status = 0
        bulk_register_record.personal_info = personal_info.model_dump()

        # Check the length of personal info content
        if (
            len(json.dumps(bulk_register_record.personal_info).encode("utf-8"))
            > config.PERSONAL_INFO_MESSAGE_SIZE_LIMIT
        ):
            errs.append(
                RecordErrorDetail(
                    row_num=i,
                    error_reason="PersonalInfoExceedsSizeLimit",
                )
            )

        if not errs:
            bulk_register_record_list.append(bulk_register_record)

    if len(errs) > 0:
        raise BatchPersonalInfoRegistrationValidationError(
            detail=InvalidUploadErrorDetail(record_error_details=errs)
        )

    db.add_all(bulk_register_record_list)

    await db.commit()

    assert batch.created is not None
    return json_response(
        {
            "batch_id": batch_id,
            "status": batch.status,
            "created": pytz.timezone("UTC")
            .localize(batch.created)
            .astimezone(local_tz)
            .isoformat(),
        }
    )


# GET: /share/tokens/{token_address}/personal_info/batch/{batch_id}
@router.get(
    "/tokens/{token_address}/personal_info/batch/{batch_id}",
    operation_id="RetrieveShareTokenPersonalInfoBatchRegistrationStatus",
    response_model=GetBatchRegisterPersonalInfoResponse,
    responses=get_routers_responses(404, 422),
)
async def retrieve_share_token_personal_info_batch_registration_status(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    batch_id: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
):
    """Retrieve a personal-information batch registration result.

    The response includes batch-level status and per-account registration statuses.
    The result is limited to the batch issuer and requested token address.

    Errors:
    - 404: no batch exists for the batch ID and issuer.
    - 422: a path or header parameter is invalid.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
    )

    # Upload Existence Check
    batch: Optional[BatchRegisterPersonalInfoUpload] = (
        await db.scalars(
            select(BatchRegisterPersonalInfoUpload)
            .where(
                and_(
                    BatchRegisterPersonalInfoUpload.upload_id == batch_id,
                    BatchRegisterPersonalInfoUpload.issuer_address == issuer_address,
                )
            )
            .limit(1)
        )
    ).first()
    if batch is None:
        raise HTTPException(status_code=404, detail="batch not found")

    # Get Batch Records
    record_list: Sequence[BatchRegisterPersonalInfo] = (
        await db.scalars(
            select(BatchRegisterPersonalInfo).where(
                and_(
                    BatchRegisterPersonalInfo.upload_id == batch_id,
                    BatchRegisterPersonalInfo.token_address == token_address,
                )
            )
        )
    ).all()

    return json_response(
        {
            "status": batch.status,
            "results": [
                {
                    "status": record.status,
                    "account_address": record.account_address,
                    "key_manager": record.personal_info.get("key_manager"),
                    "name": record.personal_info.get("name"),
                    "postal_code": record.personal_info.get("postal_code"),
                    "address": record.personal_info.get("address"),
                    "email": record.personal_info.get("email"),
                    "birth": record.personal_info.get("birth"),
                    "is_corporate": record.personal_info.get("is_corporate"),
                    "tax_category": record.personal_info.get("tax_category"),
                }
                for record in record_list
            ],
        }
    )


# GET: /share/tokens/{token_address}/lock_events
@router.get(
    "/tokens/{token_address}/lock_events",
    operation_id="ListShareTokenLockUnlockEvents",
    response_model=ListAllTokenLockEventsResponse,
    responses=get_routers_responses(422),
)
async def list_share_token_lock_unlock_events(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    request_query: Annotated[ListAllTokenLockEventsQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List lock and unlock events for an ibetShare token.

    Results can be filtered, sorted, and paginated.
    The optional `issuer-address` header narrows results to one issuer.
    Failed tokens are excluded.

    Errors:
    - 422: a path, header, or query parameter is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Request parameters
    offset = request_query.offset
    limit = request_query.limit
    sort_item = request_query.sort_item
    sort_order = request_query.sort_order

    # Base query
    stmt_lock = (
        select(
            literal(value=LockEventCategory.Lock.value, type_=String).label("category"),
            literal(0).label("source_event_order"),
            IDXLock.id.label("source_event_id"),
            IDXLock.is_forced.label("is_forced"),
            IDXLock.transaction_hash.label("transaction_hash"),
            IDXLock.msg_sender.label("msg_sender"),
            IDXLock.token_address.label("token_address"),
            IDXLock.lock_address.label("lock_address"),
            IDXLock.account_address.label("account_address"),
            null().label("recipient_address"),
            IDXLock.value.label("value"),
            IDXLock.data.label("data"),
            IDXLock.block_timestamp.label("block_timestamp"),
            Token.issuer_address.label("issuer_address"),
            Token.type.label("token_type"),
        )
        .join(Token, IDXLock.token_address == Token.token_address)
        .where(
            and_(
                Token.type == TokenType.IBET_SHARE,
                Token.token_address == token_address,
                Token.token_status != TokenStatus.FAILED,
            )
        )
    )
    if issuer_address is not None:
        stmt_lock = stmt_lock.where(Token.issuer_address == issuer_address)

    stmt_unlock = (
        select(
            literal(value=LockEventCategory.Unlock.value, type_=String).label(
                "category"
            ),
            literal(1).label("source_event_order"),
            IDXUnlock.id.label("source_event_id"),
            IDXUnlock.is_forced.label("is_forced"),
            IDXUnlock.transaction_hash.label("transaction_hash"),
            IDXUnlock.msg_sender.label("msg_sender"),
            IDXUnlock.token_address.label("token_address"),
            IDXUnlock.lock_address.label("lock_address"),
            IDXUnlock.account_address.label("account_address"),
            IDXUnlock.recipient_address.label("recipient_address"),
            IDXUnlock.value.label("value"),
            IDXUnlock.data.label("data"),
            IDXUnlock.block_timestamp.label("block_timestamp"),
            Token.issuer_address.label("issuer_address"),
            Token.type.label("token_type"),
        )
        .join(Token, IDXUnlock.token_address == Token.token_address)
        .where(
            and_(
                Token.type == TokenType.IBET_SHARE,
                Token.token_address == token_address,
                Token.token_status != TokenStatus.FAILED,
            )
        )
    )
    if issuer_address is not None:
        stmt_unlock = stmt_unlock.where(Token.issuer_address == issuer_address)

    lock_total = await db.scalar(
        select(func.count()).select_from(stmt_lock.subquery()).order_by(None)
    )
    unlock_total = await db.scalar(
        select(func.count()).select_from(stmt_unlock.subquery()).order_by(None)
    )
    total = (lock_total or 0) + (unlock_total or 0)

    # Filter
    match request_query.category:
        case LockEventCategory.Lock.value:
            all_lock_event_alias = aliased(stmt_lock.subquery("all_lock_event"))
        case LockEventCategory.Unlock.value:
            all_lock_event_alias = aliased(stmt_unlock.subquery("all_lock_event"))
        case _:
            all_lock_event_alias = aliased(
                stmt_lock.union_all(stmt_unlock).subquery("all_lock_event")
            )
    stmt = select(all_lock_event_alias)

    if request_query.msg_sender is not None:
        stmt = stmt.where(all_lock_event_alias.c.msg_sender == request_query.msg_sender)
    if request_query.account_address is not None:
        stmt = stmt.where(
            all_lock_event_alias.c.account_address == request_query.account_address
        )
    if request_query.lock_address is not None:
        stmt = stmt.where(
            all_lock_event_alias.c.lock_address == request_query.lock_address
        )
    if request_query.recipient_address is not None:
        stmt = stmt.where(
            all_lock_event_alias.c.recipient_address == request_query.recipient_address
        )

    count = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(all_lock_event_alias)
        .order_by(None)
    )

    # Sort
    match sort_item:
        case ListAllTokenLockEventsSortItem.account_address:
            sort_attr = all_lock_event_alias.c.account_address
        case ListAllTokenLockEventsSortItem.lock_address:
            sort_attr = all_lock_event_alias.c.lock_address
        case ListAllTokenLockEventsSortItem.recipient_address:
            sort_attr = all_lock_event_alias.c.recipient_address
        case ListAllTokenLockEventsSortItem.value:
            sort_attr = all_lock_event_alias.c.value
        case _:
            sort_attr = all_lock_event_alias.c.block_timestamp

    if sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
        if sort_item == ListAllTokenLockEventsSortItem.block_timestamp.value:
            stmt = stmt.order_by(
                all_lock_event_alias.c.source_event_order,
                all_lock_event_alias.c.source_event_id,
            )
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
        if sort_item == ListAllTokenLockEventsSortItem.block_timestamp.value:
            stmt = stmt.order_by(
                desc(all_lock_event_alias.c.source_event_order),
                desc(all_lock_event_alias.c.source_event_id),
            )

    if sort_item != ListAllTokenLockEventsSortItem.block_timestamp:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(all_lock_event_alias.c.block_timestamp))

    # Pagination
    if offset is not None:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)

    lock_events = (await db.execute(stmt)).tuples().all()

    resp_data: list[dict[str, Any]] = []
    for lock_event in lock_events:
        share_contract = await IbetShareContract(lock_event.token_address).get()
        if lock_event.block_timestamp is None:
            continue
        block_timestamp_utc = pytz.timezone("UTC").localize(lock_event.block_timestamp)
        resp_data.append(
            {
                "category": lock_event.category,
                "is_forced": lock_event.is_forced,
                "transaction_hash": lock_event.transaction_hash,
                "msg_sender": lock_event.msg_sender,
                "issuer_address": lock_event.issuer_address,
                "token_address": lock_event.token_address,
                "token_type": lock_event.token_type,
                "token_name": share_contract.name,
                "lock_address": lock_event.lock_address,
                "account_address": lock_event.account_address,
                "recipient_address": lock_event.recipient_address,
                "value": lock_event.value,
                "data": lock_event.data,
                "block_timestamp": block_timestamp_utc.astimezone(local_tz).isoformat(),
            }
        )

    data: dict[str, Any] = {
        "result_set": {
            "count": count,
            "offset": offset,
            "limit": limit,
            "total": total,
        },
        "events": resp_data,
    }
    return json_response(data)


# POST: /share/transfers
@router.post(
    "/transfers",
    operation_id="TransferShareTokenOwnership",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def transfer_share_token_ownership(
    db: DBAsyncSession,
    request: Request,
    token: IbetShareTransfer,
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Force-transfer ibetShare ownership.

    A successful response means the forced transfer is complete.
    The transfer may not appear immediately in position or transfer-history queries.

    Authentication accepts a valid EOA password or issuer auth token.
    The token must belong to the issuer and must be ready for operation.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: no matching non-failed token exists for the issuer and address.
    - 422: a request header or body is invalid, or an encrypted EOA password cannot be decoded.
    - 503 `SendTransactionError` (code 2): the transfer transaction could not be sent or reverted.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Check that it is a token that has been issued.
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token.token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    try:
        await IbetShareContract(token.token_address).forced_transfer(
            tx_params=ForcedTransferParams(**token.model_dump()),
            tx_sender=issuer_address,
            tx_sender_key=private_key,
        )
    except SendTransactionError, ContractRevertError:
        raise SendTransactionError("failed to send transaction")

    return


# GET: /share/transfers/{token_address}
@router.get(
    "/transfers/{token_address}",
    operation_id="ListShareTokenTransferHistory",
    response_model=TransferHistoryResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_share_token_transfer_history(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    query: Annotated[ListTransferHistoryQuery, Query()],
):
    """List share-token transfer history.

    Results include the issuer's current personal information for source and destination accounts.
    Transfers can be filtered, stably sorted, and paginated.

    The token must exist, must not be failed, and must not be pending initial update processing.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable.
    - 404: no non-failed ibetShare token exists at `token_address`.
    - 422: a path or query parameter is invalid.
    """
    # Check if the token has been issued
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get transfer history
    from_address_personal_info = aliased(IDXPersonalInfo)
    to_address_personal_info = aliased(IDXPersonalInfo)
    stmt = (
        select(
            IDXTransfer,
            Nullable(from_address_personal_info),
            Nullable(to_address_personal_info),
        )
        .outerjoin(
            from_address_personal_info,
            and_(
                from_address_personal_info.issuer_address == _token.issuer_address,
                IDXTransfer.from_address == from_address_personal_info.account_address,
            ),
        )
        .outerjoin(
            to_address_personal_info,
            and_(
                to_address_personal_info.issuer_address == _token.issuer_address,
                IDXTransfer.to_address == to_address_personal_info.account_address,
            ),
        )
        .where(IDXTransfer.token_address == token_address)
    )
    total = await db.scalar(
        stmt.with_only_columns(func.count()).select_from(IDXTransfer).order_by(None)
    )

    # Filter
    if query.block_timestamp_from is not None:
        stmt = stmt.where(
            IDXTransfer.block_timestamp
            >= local_tz.localize(query.block_timestamp_from)
            .astimezone(UTC)
            .replace(tzinfo=None)
        )
    if query.block_timestamp_to is not None:
        stmt = stmt.where(
            IDXTransfer.block_timestamp
            <= local_tz.localize(query.block_timestamp_to)
            .astimezone(UTC)
            .replace(tzinfo=None)
        )
    if query.from_address is not None:
        stmt = stmt.where(IDXTransfer.from_address == query.from_address)
    if query.to_address is not None:
        stmt = stmt.where(IDXTransfer.to_address == query.to_address)
    if query.from_address_name:
        stmt = stmt.where(
            from_address_personal_info._personal_info["name"]  # type: ignore
            .as_string()
            .like("%" + query.from_address_name + "%")
        )
    if query.to_address_name:
        stmt = stmt.where(
            to_address_personal_info._personal_info["name"]  # type: ignore
            .as_string()
            .like("%" + query.to_address_name + "%")
        )
    if query.amount is not None and query.amount_operator is not None:
        match query.amount_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.where(IDXTransfer.amount == query.amount)
            case ValueOperator.GTE:
                stmt = stmt.where(IDXTransfer.amount >= query.amount)
            case ValueOperator.LTE:
                stmt = stmt.where(IDXTransfer.amount <= query.amount)
    if query.source_event is not None:
        stmt = stmt.where(IDXTransfer.source_event == query.source_event)
    if query.data is not None:
        stmt = stmt.where(cast(IDXTransfer.data, String).like("%" + query.data + "%"))
    if query.message is not None:
        stmt = stmt.where(IDXTransfer.message == query.message)
    count = await db.scalar(
        stmt.with_only_columns(func.count()).select_from(IDXTransfer).order_by(None)
    )

    # Sort
    match query.sort_item:
        case ListTransferHistorySortItem.FROM_ADDRESS:
            sort_attr = IDXTransfer.from_address
        case ListTransferHistorySortItem.TO_ADDRESS:
            sort_attr = IDXTransfer.to_address
        case ListTransferHistorySortItem.FROM_ADDRESS_NAME:
            sort_attr = from_address_personal_info._personal_info["name"].as_string()  # type: ignore
        case ListTransferHistorySortItem.TO_ADDRESS_NAME:
            sort_attr = to_address_personal_info._personal_info["name"].as_string()  # type: ignore
        case ListTransferHistorySortItem.AMOUNT:
            sort_attr = IDXTransfer.amount
        case _:
            sort_attr = IDXTransfer.block_timestamp

    if query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
        if query.sort_item == ListTransferHistorySortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(IDXTransfer.id)
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
        if query.sort_item == ListTransferHistorySortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(desc(IDXTransfer.id))
    if query.sort_item != ListTransferHistorySortItem.BLOCK_TIMESTAMP:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(IDXTransfer.block_timestamp))

    # Pagination
    if query.limit is not None:
        stmt = stmt.limit(query.limit)
    if query.offset is not None:
        stmt = stmt.offset(query.offset)

    _transfers: Sequence[
        tuple[IDXTransfer, IDXPersonalInfo | None, IDXPersonalInfo | None]
    ] = (await db.execute(stmt)).tuples().all()

    transfer_history: list[dict[str, Any]] = []
    for _transfer, _from_address_personal_info, _to_address_personal_info in _transfers:
        if _transfer.block_timestamp is None:
            continue
        block_timestamp_utc = pytz.timezone("UTC").localize(_transfer.block_timestamp)
        transfer_history.append(
            {
                "transaction_hash": _transfer.transaction_hash,
                "token_address": token_address,
                "from_address": _transfer.from_address,
                "from_address_personal_information": (
                    _from_address_personal_info.personal_info
                    if _from_address_personal_info is not None
                    else None
                ),
                "to_address": _transfer.to_address,
                "to_address_personal_information": (
                    _to_address_personal_info.personal_info
                    if _to_address_personal_info is not None
                    else None
                ),
                "amount": _transfer.amount,
                "source_event": _transfer.source_event,
                "data": _transfer.data,
                "block_timestamp": block_timestamp_utc.astimezone(local_tz).isoformat(),
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": query.offset,
                "limit": query.limit,
                "total": total,
            },
            "transfer_history": transfer_history,
        }
    )


# GET: /share/transfer_approvals
@router.get(
    "/transfer_approvals",
    operation_id="ListAllShareTokenTransferApprovalHistory",
    response_model=TransferApprovalsResponse,
    responses=get_routers_responses(422),
)
async def list_all_share_token_transfer_approval_history(
    db: DBAsyncSession,
    get_query: Annotated[ListTransferApprovalHistoryQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List transfer-approval summary counts by issuer and share token.

    The summaries include unapproved, escrow-finished, transferred, and canceled counts.
    Failed tokens are excluded.
    Results can be filtered by issuer and paginated.

    Errors:
    - 422: a header or query parameter is invalid.
    """
    # Create a subquery for 'status' added IDXTransferApproval
    subquery = aliased(
        IDXTransferApproval,
        select(
            IDXTransferApproval,
            TransferApprovalHistory,
            case(
                (
                    and_(
                        IDXTransferApproval.escrow_finished == True,
                        IDXTransferApproval.transfer_approved == None,
                        TransferApprovalHistory.operation_type == None,
                    ),
                    1,
                ),  # EscrowFinish(escrow_finished)
                (
                    and_(
                        IDXTransferApproval.transfer_approved == None,
                        TransferApprovalHistory.operation_type
                        == TransferApprovalOperationType.APPROVE.value,
                    ),
                    2,
                ),  # Approve(operation completed, event synchronizing)
                (
                    IDXTransferApproval.transfer_approved == True,
                    2,
                ),  # Approve(transferred)
                (
                    and_(
                        IDXTransferApproval.cancelled == None,
                        TransferApprovalHistory.operation_type
                        == TransferApprovalOperationType.CANCEL.value,
                    ),
                    3,
                ),  # Cancel(operation completed, event synchronizing)
                (IDXTransferApproval.cancelled == True, 3),  # Cancel(canceled)
                else_=0,  # ApplyFor(unapproved)
            ).label("status"),
        )
        .outerjoin(
            TransferApprovalHistory,
            and_(
                IDXTransferApproval.token_address
                == TransferApprovalHistory.token_address,
                IDXTransferApproval.exchange_address
                == TransferApprovalHistory.exchange_address,
                IDXTransferApproval.application_id
                == TransferApprovalHistory.application_id,
            ),
        )
        .subquery(),
    )

    # Get transfer approval history
    stmt = (
        select(
            Token.issuer_address,
            subquery.token_address,
            func.count(subquery.id),
            func.count(case((literal_column("status") == 0, 1))),
            func.count(case((literal_column("status") == 1, 1))),
            func.count(case((literal_column("status") == 2, 1))),
            func.count(case((literal_column("status") == 3, 1))),
        )
        .join(Token, subquery.token_address == Token.token_address)
        .where(
            and_(
                Token.type == TokenType.IBET_SHARE,
                Token.token_status != TokenStatus.FAILED,
            )
        )
    )
    if issuer_address is not None:
        stmt = stmt.where(Token.issuer_address == issuer_address)

    stmt = stmt.group_by(Token.issuer_address, subquery.token_address).order_by(
        Token.issuer_address, subquery.token_address
    )

    total = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # NOTE: Because no filtering is performed, `total` and `count` have the same value.
    count = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _transfer_approvals = (await db.execute(stmt)).tuples().all()

    transfer_approvals: list[dict[str, Any]] = []
    for (
        issuer_address,
        token_address,
        application_count,
        unapproved_count,
        escrow_finished_count,
        transferred_count,
        canceled_count,
    ) in _transfer_approvals:
        transfer_approvals.append(
            {
                "issuer_address": issuer_address,
                "token_address": token_address,
                "application_count": application_count,
                "unapproved_count": unapproved_count,
                "escrow_finished_count": escrow_finished_count,
                "transferred_count": transferred_count,
                "canceled_count": canceled_count,
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "transfer_approvals": transfer_approvals,
        }
    )


# GET: /share/transfer_approvals/{token_address}
@router.get(
    "/transfer_approvals/{token_address}",
    operation_id="ListSpecificShareTokenTransferApprovalHistory",
    response_model=TransferApprovalHistoryResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_specific_share_token_transfer_approval_history(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    get_query: Annotated[ListSpecificTokenTransferApprovalHistoryQuery, Query()],
):
    """List transfer-approval applications for one ibetShare token.

    Applications include their current status and available personal information.
    Results support time, address, name, amount, ID, and status filters with sorting and pagination.

    The token must exist and be ready for operation.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable.
    - 404: no non-failed ibetShare token exists at `token_address`.
    - 422: a path or query parameter is invalid.
    """
    # Get token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Create a subquery for 'status' added IDXTransferApproval
    subquery = aliased(
        IDXTransferApproval,
        select(
            IDXTransferApproval,
            TransferApprovalHistory,
            case(
                (
                    and_(
                        IDXTransferApproval.escrow_finished == True,
                        IDXTransferApproval.transfer_approved == None,
                        TransferApprovalHistory.operation_type == None,
                    ),
                    1,
                ),  # EscrowFinish(escrow_finished)
                (
                    and_(
                        IDXTransferApproval.transfer_approved == None,
                        TransferApprovalHistory.operation_type
                        == TransferApprovalOperationType.APPROVE.value,
                    ),
                    2,
                ),  # Approve(operation completed, event synchronizing)
                (
                    IDXTransferApproval.transfer_approved == True,
                    2,
                ),  # Approve(transferred)
                (
                    and_(
                        IDXTransferApproval.cancelled == None,
                        TransferApprovalHistory.operation_type
                        == TransferApprovalOperationType.CANCEL.value,
                    ),
                    3,
                ),  # Cancel(operation completed, event synchronizing)
                (IDXTransferApproval.cancelled == True, 3),  # Cancel(canceled)
                else_=0,  # ApplyFor(unapproved)
            ).label("status"),
        )
        .outerjoin(
            TransferApprovalHistory,
            and_(
                IDXTransferApproval.token_address
                == TransferApprovalHistory.token_address,
                IDXTransferApproval.exchange_address
                == TransferApprovalHistory.exchange_address,
                IDXTransferApproval.application_id
                == TransferApprovalHistory.application_id,
            ),
        )
        .subquery(),
    )

    # Get transfer approval history
    from_address_personal_info = aliased(IDXPersonalInfo)
    to_address_personal_info = aliased(IDXPersonalInfo)
    stmt = (
        select(
            subquery,
            literal_column("status", type_=Integer),
            # Snapshot Personal Information
            Nullable(TransferApprovalHistory.from_address_personal_info),
            Nullable(TransferApprovalHistory.to_address_personal_info),
            # Latest Personal Information
            Nullable(from_address_personal_info),
            Nullable(to_address_personal_info),
        )
        .join(Token, subquery.token_address == Token.token_address)
        .outerjoin(
            TransferApprovalHistory,
            and_(
                TransferApprovalHistory.token_address == token_address,
                subquery.token_address == TransferApprovalHistory.token_address,
                subquery.exchange_address == TransferApprovalHistory.exchange_address,
                subquery.application_id == TransferApprovalHistory.application_id,
            ),
        )
        .outerjoin(
            from_address_personal_info,
            and_(
                Token.issuer_address == from_address_personal_info.issuer_address,
                subquery.from_address == from_address_personal_info.account_address,
            ),
        )
        .outerjoin(
            to_address_personal_info,
            and_(
                Token.issuer_address == to_address_personal_info.issuer_address,
                subquery.to_address == to_address_personal_info.account_address,
            ),
        )
        .where(subquery.token_address == token_address)
    )

    total = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # Search Filter
    # - Datetimes are stored as naive UTC. Interpret inputs in config.TZ.
    for field, value, is_lower_bound in (
        (subquery.application_datetime, get_query.application_datetime_from, True),
        (subquery.application_datetime, get_query.application_datetime_to, False),
        (subquery.approval_datetime, get_query.approval_datetime_from, True),
        (subquery.approval_datetime, get_query.approval_datetime_to, False),
    ):
        if value is not None:
            utc_value = local_tz.localize(value).astimezone(UTC).replace(tzinfo=None)
            stmt = stmt.where(
                field >= utc_value if is_lower_bound else field <= utc_value
            )

    for name, snapshot, latest in (
        (
            get_query.from_address_name,
            TransferApprovalHistory.from_address_personal_info,
            from_address_personal_info._personal_info,  # type: ignore[reportPrivateUsage]
        ),
        (
            get_query.to_address_name,
            TransferApprovalHistory.to_address_personal_info,
            to_address_personal_info._personal_info,  # type: ignore[reportPrivateUsage]
        ),
    ):
        if name:
            # JSON null and SQL NULL both deserialize to None. Only fall back
            # when the entire snapshot is absent, not when its name is missing.
            response_name = case(
                (
                    or_(snapshot.is_(None), cast(snapshot, String) == "null"),
                    latest["name"].as_string(),
                ),
                else_=snapshot["name"].as_string(),
            )
            stmt = stmt.where(response_name.like("%" + name + "%"))

    if get_query.amount is not None and get_query.amount_operator is not None:
        match get_query.amount_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.where(subquery.amount == get_query.amount)
            case ValueOperator.GTE:
                stmt = stmt.where(subquery.amount >= get_query.amount)
            case ValueOperator.LTE:
                stmt = stmt.where(subquery.amount <= get_query.amount)
    if get_query.ids is not None:
        stmt = stmt.where(subquery.id.in_(get_query.ids))
    if get_query.from_address is not None:
        stmt = stmt.where(subquery.from_address == get_query.from_address)
    if get_query.to_address is not None:
        stmt = stmt.where(subquery.to_address == get_query.to_address)
    if get_query.status is not None:
        stmt = stmt.where(literal_column("status").in_(get_query.status))

    count = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # Sort
    match get_query.sort_item:
        case ListTransferApprovalHistorySortItem.ID:
            sort_attr = subquery.id
        case ListTransferApprovalHistorySortItem.EXCHANGE_ADDRESS:
            sort_attr = subquery.exchange_address
        case ListTransferApprovalHistorySortItem.APPLICATION_ID:
            sort_attr = subquery.application_id
        case ListTransferApprovalHistorySortItem.FROM_ADDRESS:
            sort_attr = subquery.from_address
        case ListTransferApprovalHistorySortItem.TO_ADDRESS:
            sort_attr = subquery.to_address
        case ListTransferApprovalHistorySortItem.AMOUNT:
            sort_attr = subquery.amount
        case ListTransferApprovalHistorySortItem.APPLICATION_DATETIME:
            sort_attr = subquery.application_datetime
        case ListTransferApprovalHistorySortItem.APPROVAL_DATETIME:
            sort_attr = subquery.approval_datetime
        case _:
            sort_attr = literal_column("status", type_=Integer)
    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
    else:  # DESC
        stmt = stmt.order_by(sort_attr.desc())
    if get_query.sort_item != IDXTransferApprovalsSortItem.ID:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(subquery.id))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _transfer_approvals: Sequence[
        tuple[
            IDXTransferApproval,
            int,
            dict[str, Any] | None,
            dict[str, Any] | None,
            IDXPersonalInfo | None,
            IDXPersonalInfo | None,
        ]
    ] = (await db.execute(stmt)).tuples().all()

    transfer_approval_history: list[dict[str, Any]] = []
    for (
        _transfer_approval,
        status,
        _from_address_snapshot_personal_info,
        _to_address_snapshot_personal_info,
        _from_address_latest_personal_info,
        _to_address_latest_personal_info,
    ) in _transfer_approvals:
        if status == 2:
            transfer_approved = True
            cancelled = False
        elif status == 3:
            transfer_approved = False
            cancelled = True
        else:
            transfer_approved = False
            cancelled = False

        escrow_finished = False
        if _transfer_approval.exchange_address != config.ZERO_ADDRESS:
            if _transfer_approval.escrow_finished is True:
                escrow_finished = True

        if _transfer_approval.exchange_address != config.ZERO_ADDRESS:
            issuer_cancelable = False
        else:
            issuer_cancelable = True

        if _transfer_approval.application_datetime is None:
            continue
        application_datetime_utc = pytz.timezone("UTC").localize(
            _transfer_approval.application_datetime
        )
        application_datetime = application_datetime_utc.astimezone(local_tz).isoformat()

        if _transfer_approval.application_blocktimestamp is None:
            continue
        application_blocktimestamp_utc = pytz.timezone("UTC").localize(
            _transfer_approval.application_blocktimestamp
        )
        application_blocktimestamp = application_blocktimestamp_utc.astimezone(
            local_tz
        ).isoformat()

        if _transfer_approval.approval_datetime is not None:
            approval_datetime_utc = pytz.timezone("UTC").localize(
                _transfer_approval.approval_datetime
            )
            approval_datetime = approval_datetime_utc.astimezone(local_tz).isoformat()
        else:
            approval_datetime = None

        if _transfer_approval.approval_blocktimestamp is not None:
            approval_blocktimestamp_utc = pytz.timezone("UTC").localize(
                _transfer_approval.approval_blocktimestamp
            )
            approval_blocktimestamp = approval_blocktimestamp_utc.astimezone(
                local_tz
            ).isoformat()
        else:
            approval_blocktimestamp = None

        if _transfer_approval.cancellation_blocktimestamp is not None:
            cancellation_blocktimestamp_utc = pytz.timezone("UTC").localize(
                _transfer_approval.cancellation_blocktimestamp
            )
            cancellation_blocktimestamp = cancellation_blocktimestamp_utc.astimezone(
                local_tz
            ).isoformat()
        else:
            cancellation_blocktimestamp = None

        from_address_personal_info = (
            _from_address_snapshot_personal_info
            if _from_address_snapshot_personal_info is not None
            else (
                _from_address_latest_personal_info.personal_info
                if _from_address_latest_personal_info is not None
                else None
            )
        )
        to_address_personal_info = (
            _to_address_snapshot_personal_info
            if _to_address_snapshot_personal_info is not None
            else (
                _to_address_latest_personal_info.personal_info
                if _to_address_latest_personal_info is not None
                else None
            )
        )
        transfer_approval_history.append(
            {
                "id": _transfer_approval.id,
                "token_address": token_address,
                "exchange_address": _transfer_approval.exchange_address,
                "application_id": _transfer_approval.application_id,
                "from_address": _transfer_approval.from_address,
                "to_address": _transfer_approval.to_address,
                "amount": _transfer_approval.amount,
                "application_datetime": application_datetime,
                "application_blocktimestamp": application_blocktimestamp,
                "approval_datetime": approval_datetime,
                "approval_blocktimestamp": approval_blocktimestamp,
                "cancellation_blocktimestamp": cancellation_blocktimestamp,
                "cancelled": cancelled,
                "escrow_finished": escrow_finished,
                "transfer_approved": transfer_approved,
                "status": status,
                "issuer_cancelable": issuer_cancelable,
                "from_address_personal_information": from_address_personal_info,
                "to_address_personal_information": to_address_personal_info,
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "transfer_approval_history": transfer_approval_history,
        }
    )


# POST: /share/transfer_approvals/{token_address}/{id}
@router.post(
    "/transfer_approvals/{token_address}/{id}",
    operation_id="UpdateShareTokenTransferApprovalStatus",
    responses=get_routers_responses(
        ContractRevertError,
        InvalidParameterError,
        OperationNotAllowedStateError,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def update_share_token_transfer_approval_status(
    db: DBAsyncSession,
    request: Request,
    data: UpdateTransferApprovalRequest,
    token_address: Annotated[str, Path()],
    id: Annotated[int, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Approve or cancel a share-token transfer application.

    A successful response means the approval or cancellation operation is complete.
    Approval targets the transfer mechanism selected by the application's exchange address.

    Authentication accepts a valid EOA password or issuer auth token.
    The application must exist, be unprocessed, and satisfy escrow and cancellation rules.
    Personal information must already be registered for both accounts.

    Errors:
    - 400 `ContractRevertError` (contract-defined code, or code 0): a contract operation reverted.
    - 400 `InvalidParameterError` (code 1): the token is pending, or the application is terminal, duplicate, not ready after escrow, or not cancelable.
    - 400 `OperationNotAllowedStateError` (code 101): personal information is missing for the source or destination.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 404: the token or transfer-approval application does not exist.
    - 422: a path, header, or body parameter is invalid, or an encrypted EOA password cannot be decoded.
    - 503 `SendTransactionError` (code 2): a transaction could not be sent or a non-contract failure occurred.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Get token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get transfer approval history
    _transfer_approval: IDXTransferApproval | None = (
        await db.scalars(
            select(IDXTransferApproval)
            .where(
                and_(
                    IDXTransferApproval.id == id,
                    IDXTransferApproval.token_address == token_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _transfer_approval is None:
        raise HTTPException(status_code=404, detail="transfer approval not found")

    if _transfer_approval.transfer_approved is True:
        raise InvalidParameterError("already approved")
    if _transfer_approval.cancelled is True:
        raise InvalidParameterError("canceled application")
    if (
        _transfer_approval.exchange_address != config.ZERO_ADDRESS
        and _transfer_approval.escrow_finished is not True
    ):
        raise InvalidParameterError("escrow has not been finished yet")
    if (
        data.operation_type == UpdateTransferApprovalOperationType.CANCEL
        and _transfer_approval.exchange_address != config.ZERO_ADDRESS
    ):
        # Cancellation is possible only against approval of the transfer of a token contract.
        raise InvalidParameterError("application that cannot be canceled")

    transfer_approval_op: TransferApprovalHistory | None = (
        await db.scalars(
            select(TransferApprovalHistory)
            .where(
                and_(
                    TransferApprovalHistory.token_address
                    == _transfer_approval.token_address,
                    TransferApprovalHistory.exchange_address
                    == _transfer_approval.exchange_address,
                    TransferApprovalHistory.application_id
                    == _transfer_approval.application_id,
                    TransferApprovalHistory.operation_type == data.operation_type,
                )
            )
            .limit(1)
        )
    ).first()
    if transfer_approval_op is not None:
        raise InvalidParameterError("duplicate operation")

    # Check the existence of personal information data for from_address and to_address
    _from_address_personal_info: IDXPersonalInfo | None = (
        await db.scalars(
            select(IDXPersonalInfo)
            .where(
                and_(
                    IDXPersonalInfo.account_address == _transfer_approval.from_address,
                    IDXPersonalInfo.issuer_address == issuer_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _from_address_personal_info is None:
        raise OperationNotAllowedStateError(
            101, "personal information for from_address is not registered"
        )

    _to_address_personal_info: IDXPersonalInfo | None = (
        await db.scalars(
            select(IDXPersonalInfo)
            .where(
                and_(
                    IDXPersonalInfo.account_address == _transfer_approval.to_address,
                    IDXPersonalInfo.issuer_address == issuer_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _to_address_personal_info is None:
        raise OperationNotAllowedStateError(
            101, "personal information for to_address is not registered"
        )

    # Send transaction
    #  - APPROVE -> approveTransfer
    #    In the case of a transfer approval for a token, if the transaction is reverted,
    #    a cancelTransfer is performed immediately.
    #  - CANCEL -> cancelTransfer
    try:
        now = str(datetime.now(UTC).replace(tzinfo=None).timestamp())
        if data.operation_type == UpdateTransferApprovalOperationType.APPROVE:
            if _transfer_approval.exchange_address == config.ZERO_ADDRESS:
                _data = {
                    "application_id": _transfer_approval.application_id,
                    "data": now,
                }
                try:
                    await IbetShareContract(token_address).approve_transfer(
                        tx_params=ApproveTransferParams(**_data),  # type: ignore
                        tx_sender=issuer_address,
                        tx_sender_key=private_key,
                    )
                except ContractRevertError:
                    # If approveTransfer end with revert,
                    # cancelTransfer should be performed immediately.
                    # After cancelTransfer, ContractRevertError is returned.
                    try:
                        await IbetShareContract(token_address).cancel_transfer(
                            tx_params=CancelTransferParams(**_data),  # type: ignore
                            tx_sender=issuer_address,
                            tx_sender_key=private_key,
                        )
                    except ContractRevertError:
                        raise
                    except Exception:
                        raise SendTransactionError
                    # If cancel transfer is successful, approve_transfer error is raised.
                    raise
            else:
                _data = {"escrow_id": _transfer_approval.application_id, "data": now}
                escrow = IbetSecurityTokenEscrow(_transfer_approval.exchange_address)
                try:
                    await escrow.approve_transfer(
                        tx_params=EscrowApproveTransferParams(**_data),  # type: ignore
                        tx_sender=issuer_address,
                        tx_sender_key=private_key,
                    )
                except ContractRevertError:
                    # If approveTransfer end with revert, error should be thrown immediately.
                    raise
                except Exception:
                    raise SendTransactionError
        else:  # CANCEL
            _data = {"application_id": _transfer_approval.application_id, "data": now}
            try:
                await IbetShareContract(token_address).cancel_transfer(
                    tx_params=CancelTransferParams(**_data),  # type: ignore
                    tx_sender=issuer_address,
                    tx_sender_key=private_key,
                )
            except ContractRevertError:
                # If cancelTransfer end with revert, error should be thrown immediately.
                raise
            except Exception:
                raise SendTransactionError
    except SendTransactionError:
        raise SendTransactionError("failed to send transaction")

    # Record operation history
    transfer_approval_op = TransferApprovalHistory()
    transfer_approval_op.token_address = _transfer_approval.token_address
    transfer_approval_op.exchange_address = _transfer_approval.exchange_address
    transfer_approval_op.application_id = _transfer_approval.application_id
    transfer_approval_op.operation_type = data.operation_type
    transfer_approval_op.from_address_personal_info = (
        _from_address_personal_info.personal_info
    )
    transfer_approval_op.to_address_personal_info = (
        _to_address_personal_info.personal_info
    )
    db.add(transfer_approval_op)
    await db.commit()


# GET: /share/transfer_approvals/{token_address}/{id}
@router.get(
    "/transfer_approvals/{token_address}/{id}",
    operation_id="RetrieveShareTokenTransferApprovalStatus",
    response_model=TransferApprovalTokenDetailResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def retrieve_share_token_transfer_approval_status(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    id: Annotated[int, Path()],
):
    """Retrieve one share-token transfer-approval application.

    The response includes the application's current state.
    Personal information reflects the operation-time snapshot when available and otherwise the latest available record.

    The token must exist and be ready for operation.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is temporarily unavailable.
    - 404: the token or transfer-approval application does not exist.
    - 422: a path parameter is invalid.
    """
    # Get token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get transfer approval history
    _transfer_approval: IDXTransferApproval | None = (
        await db.scalars(
            select(IDXTransferApproval)
            .where(
                and_(
                    IDXTransferApproval.id == id,
                    IDXTransferApproval.token_address == token_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _transfer_approval is None:
        raise HTTPException(status_code=404, detail="transfer approval not found")

    _transfer_approval_op: TransferApprovalHistory | None = (
        await db.scalars(
            select(TransferApprovalHistory)
            .where(
                and_(
                    TransferApprovalHistory.token_address
                    == _transfer_approval.token_address,
                    TransferApprovalHistory.exchange_address
                    == _transfer_approval.exchange_address,
                    TransferApprovalHistory.application_id
                    == _transfer_approval.application_id,
                )
            )
            .limit(1)
        )
    ).first()

    status = 0
    if (
        _transfer_approval.escrow_finished is True
        and _transfer_approval.transfer_approved is not True
        and _transfer_approval_op is None
    ):
        status = 1  # EscrowFinish(escrow_finished)
    elif (
        _transfer_approval.transfer_approved is not True
        and _transfer_approval_op is not None
        and _transfer_approval_op.operation_type
        == TransferApprovalOperationType.APPROVE.value
    ):
        status = 2  # Approve(operation completed, event synchronizing)
    elif _transfer_approval.transfer_approved is True:
        status = 2  # Approve(transferred)
    elif (
        _transfer_approval.cancelled is not True
        and _transfer_approval_op is not None
        and _transfer_approval_op.operation_type
        == TransferApprovalOperationType.CANCEL.value
    ):
        status = 3  # Cancel(operation completed, event synchronizing)
    elif _transfer_approval.cancelled is True:
        status = 3  # Cancel(canceled)

    if status == 2:
        transfer_approved = True
        cancelled = False
    elif status == 3:
        transfer_approved = False
        cancelled = True
    else:
        transfer_approved = False
        cancelled = False

    escrow_finished = False
    if _transfer_approval.exchange_address != config.ZERO_ADDRESS:
        if _transfer_approval.escrow_finished is True:
            escrow_finished = True

    if _transfer_approval.exchange_address != config.ZERO_ADDRESS:
        issuer_cancelable = False
    else:
        issuer_cancelable = True

    assert _transfer_approval.application_datetime is not None
    application_datetime_utc = pytz.timezone("UTC").localize(
        _transfer_approval.application_datetime
    )
    application_datetime = application_datetime_utc.astimezone(local_tz).isoformat()

    assert _transfer_approval.application_blocktimestamp is not None
    application_blocktimestamp_utc = pytz.timezone("UTC").localize(
        _transfer_approval.application_blocktimestamp
    )
    application_blocktimestamp = application_blocktimestamp_utc.astimezone(
        local_tz
    ).isoformat()

    if _transfer_approval.approval_datetime is not None:
        approval_datetime_utc = pytz.timezone("UTC").localize(
            _transfer_approval.approval_datetime
        )
        approval_datetime = approval_datetime_utc.astimezone(local_tz).isoformat()
    else:
        approval_datetime = None

    if _transfer_approval.approval_blocktimestamp is not None:
        approval_blocktimestamp_utc = pytz.timezone("UTC").localize(
            _transfer_approval.approval_blocktimestamp
        )
        approval_blocktimestamp = approval_blocktimestamp_utc.astimezone(
            local_tz
        ).isoformat()
    else:
        approval_blocktimestamp = None

    if _transfer_approval.cancellation_blocktimestamp is not None:
        cancellation_blocktimestamp_utc = pytz.timezone("UTC").localize(
            _transfer_approval.cancellation_blocktimestamp
        )
        cancellation_blocktimestamp = cancellation_blocktimestamp_utc.astimezone(
            local_tz
        ).isoformat()
    else:
        cancellation_blocktimestamp = None

    # Get personal information of account address
    # NOTE:
    #   If the transfer approval operation has already been performed, get the data at that time.
    #   Otherwise, get the latest data.
    if (
        _transfer_approval_op is not None
        and _transfer_approval_op.from_address_personal_info is not None
        and _transfer_approval_op.to_address_personal_info is not None
    ):
        _from_address_personal_info = _transfer_approval_op.from_address_personal_info
        _to_address_personal_info = _transfer_approval_op.to_address_personal_info
    else:
        _from_account: IDXPersonalInfo | None = (
            await db.scalars(
                select(IDXPersonalInfo)
                .where(
                    and_(
                        IDXPersonalInfo.account_address
                        == _transfer_approval.from_address,
                        IDXPersonalInfo.issuer_address == _token.issuer_address,
                    )
                )
                .limit(1)
            )
        ).first()
        _from_address_personal_info = (
            _from_account.personal_info if _from_account is not None else None
        )

        _to_account: IDXPersonalInfo | None = (
            await db.scalars(
                select(IDXPersonalInfo)
                .where(
                    and_(
                        IDXPersonalInfo.account_address
                        == _transfer_approval.to_address,
                        IDXPersonalInfo.issuer_address == _token.issuer_address,
                    )
                )
                .limit(1)
            )
        ).first()
        _to_address_personal_info = (
            _to_account.personal_info if _to_account is not None else None
        )

    history = {
        "id": _transfer_approval.id,
        "token_address": token_address,
        "exchange_address": _transfer_approval.exchange_address,
        "application_id": _transfer_approval.application_id,
        "from_address": _transfer_approval.from_address,
        "from_address_personal_information": _from_address_personal_info,
        "to_address": _transfer_approval.to_address,
        "to_address_personal_information": _to_address_personal_info,
        "amount": _transfer_approval.amount,
        "application_datetime": application_datetime,
        "application_blocktimestamp": application_blocktimestamp,
        "approval_datetime": approval_datetime,
        "approval_blocktimestamp": approval_blocktimestamp,
        "cancellation_blocktimestamp": cancellation_blocktimestamp,
        "cancelled": cancelled,
        "escrow_finished": escrow_finished,
        "transfer_approved": transfer_approved,
        "status": status,
        "issuer_cancelable": issuer_cancelable,
    }

    return json_response(history)


# POST: /share/bulk_transfer
@router.post(
    "/bulk_transfer",
    operation_id="BulkTransferShareTokenOwnership",
    response_model=BulkTransferUploadIdResponse,
    responses=get_routers_responses(
        InvalidParameterError,
        TokenNotExistError,
        NonTransferableTokenError,
        MultipleTokenTransferNotAllowedError,
        AuthorizationError,
        422,
    ),
)
async def bulk_transfer_share_token_ownership(
    db: DBAsyncSession,
    request: Request,
    transfer_req: IbetShareBulkTransferRequest,
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Accept multiple forced share transfers for queued processing.

    A successful response accepts the batch and returns its `upload_id`.
    Poll the upload and record endpoints with that ID to confirm batch and item completion.

    Authentication accepts a valid EOA password or issuer auth token.
    Every item must reference the same token, and that token must belong to the issuer and be ready for operation.

    Errors:
    - 400 `InvalidParameterError` (code 1): request validation fails.
    - 400 `TokenNotExistError` (code 7): the common token address was not issued by the issuer.
    - 400 `NonTransferableTokenError` (code 8): the token is temporarily unavailable.
    - 400 `MultipleTokenTransferNotAllowedError` (code 9): the list contains multiple token addresses.
    - 401 `AuthorizationError` (code 1): the issuer does not exist or neither supplied credential is valid.
    - 422: a request header or body is invalid, or an encrypted EOA password cannot be decoded.
    """
    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the same token address is set.
    token_addr_set: set[str] = set()
    for _transfer in transfer_req.transfer_list:
        token_addr_set.add(_transfer.token_address)

    if len(token_addr_set) > 1:
        raise MultipleTokenTransferNotAllowedError(
            "All token_address must be the same."
        )
    token_address = token_addr_set.pop()

    # Verify that the tokens are issued by the issuer_address
    _issued_token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_SHARE,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _issued_token is None:
        raise TokenNotExistError(f"token not found: {token_address}")
    if _issued_token.token_status == TokenStatus.PENDING:
        raise NonTransferableTokenError(
            f"this token is temporarily unavailable: {token_address}"
        )

    # Generate upload_id
    upload_id = str(uuid.uuid4())

    # add bulk transfer upload record
    _bulk_transfer_upload = BulkTransferUpload()
    _bulk_transfer_upload.upload_id = upload_id
    _bulk_transfer_upload.issuer_address = issuer_address
    _bulk_transfer_upload.token_type = TokenType.IBET_SHARE
    _bulk_transfer_upload.token_address = token_address
    _bulk_transfer_upload.status = 0
    db.add(_bulk_transfer_upload)

    # Add bulk transfer records
    for _transfer in transfer_req.transfer_list:
        _bulk_transfer = BulkTransfer()
        _bulk_transfer.issuer_address = issuer_address
        _bulk_transfer.upload_id = upload_id
        _bulk_transfer.token_address = _transfer.token_address
        _bulk_transfer.token_type = TokenType.IBET_SHARE
        _bulk_transfer.from_address = _transfer.from_address
        _bulk_transfer.to_address = _transfer.to_address
        _bulk_transfer.amount = _transfer.amount
        _bulk_transfer.status = 0
        db.add(_bulk_transfer)

    await db.commit()

    return json_response({"upload_id": upload_id})


# GET: /share/bulk_transfer
@router.get(
    "/bulk_transfer",
    operation_id="ListShareTokenBulkTransfers",
    response_model=BulkTransferUploadResponse,
    responses=get_routers_responses(422),
)
async def list_share_token_bulk_transfers(
    db: DBAsyncSession,
    get_query: Annotated[ListBulkTransferUploadQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List accepted share-token bulk-transfer uploads.

    Results can be filtered by issuer or token and paginated.
    Each returned status is the upload-level processing state.

    Errors:
    - 422: a header or query parameter is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Select statement
    if issuer_address is None:
        stmt = (
            select(BulkTransferUpload)
            .where(BulkTransferUpload.token_type == TokenType.IBET_SHARE)
            .order_by(BulkTransferUpload.issuer_address)
        )
    else:
        stmt = select(BulkTransferUpload).where(
            and_(
                BulkTransferUpload.issuer_address == issuer_address,
                BulkTransferUpload.token_type == TokenType.IBET_SHARE,
            )
        )

    if get_query.token_address is not None:
        upload_id_subquery = (
            select(distinct(BulkTransfer.upload_id).label("upload_id"))
            .where(BulkTransfer.token_address == get_query.token_address)
            .subquery()
        )
        stmt = stmt.join(
            upload_id_subquery,
            upload_id_subquery.c.upload_id == BulkTransferUpload.upload_id,
        )

    total = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BulkTransferUpload)
        .order_by(None)
    )
    count = total

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    # Get bulk transfer upload list
    _uploads: Sequence[BulkTransferUpload] = (await db.scalars(stmt)).all()
    uploads: list[dict[str, Any]] = []
    for _upload in _uploads:
        if _upload.created is None:
            continue
        created_utc = pytz.timezone("UTC").localize(_upload.created)
        uploads.append(
            {
                "issuer_address": _upload.issuer_address,
                "token_type": _upload.token_type,
                "token_address": _upload.token_address,
                "upload_id": _upload.upload_id,
                "status": _upload.status,
                "created": created_utc.astimezone(local_tz).isoformat(),
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "bulk_transfer_uploads": uploads,
        }
    )


# GET: /share/bulk_transfer/{upload_id}
@router.get(
    "/bulk_transfer/{upload_id}",
    operation_id="RetrieveShareTokenBulkTransfer",
    response_model=BulkTransferUploadRecordResponse,
    responses=get_routers_responses(404, 422),
)
async def retrieve_share_token_bulk_transfer(
    db: DBAsyncSession,
    upload_id: Annotated[str, Path()],
    get_query: Annotated[ListBulkTransferQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """Retrieve records for one share-token bulk-transfer upload.

    Records can be filtered by issuer and paginated.
    Each record includes source and destination personal information, processing status, and transaction error details.

    Errors:
    - 404: no matching share bulk-transfer records exist for the upload.
    - 422: a path, header, or query parameter is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Select statement
    from_address_personal_info = aliased(IDXPersonalInfo)
    to_address_personal_info = aliased(IDXPersonalInfo)
    if issuer_address is None:
        stmt = (
            select(
                BulkTransfer,
                Nullable(from_address_personal_info),
                Nullable(to_address_personal_info),
            )
            .where(
                and_(
                    BulkTransfer.upload_id == upload_id,
                    BulkTransfer.token_type == TokenType.IBET_SHARE,
                )
            )
            .outerjoin(
                from_address_personal_info,
                and_(
                    BulkTransfer.issuer_address
                    == from_address_personal_info.issuer_address,
                    BulkTransfer.from_address
                    == from_address_personal_info.account_address,
                ),
            )
            .outerjoin(
                to_address_personal_info,
                and_(
                    BulkTransfer.issuer_address
                    == to_address_personal_info.issuer_address,
                    BulkTransfer.to_address == to_address_personal_info.account_address,
                ),
            )
            .order_by(BulkTransfer.issuer_address)
        )
    else:
        stmt = (
            select(
                BulkTransfer,
                Nullable(from_address_personal_info),
                Nullable(to_address_personal_info),
            )
            .where(
                and_(
                    BulkTransfer.issuer_address == issuer_address,
                    BulkTransfer.upload_id == upload_id,
                    BulkTransfer.token_type == TokenType.IBET_SHARE,
                )
            )
            .outerjoin(
                from_address_personal_info,
                and_(
                    BulkTransfer.issuer_address
                    == from_address_personal_info.issuer_address,
                    BulkTransfer.from_address
                    == from_address_personal_info.account_address,
                ),
            )
            .outerjoin(
                to_address_personal_info,
                and_(
                    BulkTransfer.issuer_address
                    == to_address_personal_info.issuer_address,
                    BulkTransfer.to_address == to_address_personal_info.account_address,
                ),
            )
        )

    total = await db.scalar(
        stmt.with_only_columns(func.count()).select_from(BulkTransfer).order_by(None)
    )
    count = total

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    # Get bulk transfer upload list
    _bulk_transfers: Sequence[
        tuple[BulkTransfer, IDXPersonalInfo | None, IDXPersonalInfo | None]
    ] = (await db.execute(stmt)).tuples().all()
    bulk_transfers: list[dict[str, Any]] = []
    for (
        _bulk_transfer,
        _from_address_personal_info,
        _to_address_personal_info,
    ) in _bulk_transfers:
        bulk_transfers.append(
            {
                "issuer_address": _bulk_transfer.issuer_address,
                "token_type": _bulk_transfer.token_type,
                "upload_id": _bulk_transfer.upload_id,
                "token_address": _bulk_transfer.token_address,
                "from_address": _bulk_transfer.from_address,
                "from_address_personal_information": (
                    _from_address_personal_info.personal_info
                    if _from_address_personal_info is not None
                    else None
                ),
                "to_address": _bulk_transfer.to_address,
                "to_address_personal_information": (
                    _to_address_personal_info.personal_info
                    if _to_address_personal_info is not None
                    else None
                ),
                "amount": _bulk_transfer.amount,
                "status": _bulk_transfer.status,
                "transaction_error_code": _bulk_transfer.transaction_error_code,
                "transaction_error_message": _bulk_transfer.transaction_error_message,
            }
        )

    if len(bulk_transfers) < 1:
        raise HTTPException(status_code=404, detail="bulk transfer not found")

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "bulk_transfer_upload_records": bulk_transfers,
        }
    )

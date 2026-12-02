(* One request may be outstanding. The host writes CanTxFrame first, then
   commits with the next sequence and holds both until CanTxResultSequence. *)
CanTxTimer(IN := CanTxAcceptedSequence <> CanTxResultSequence, PT := T#1s);
IF CanTxResultSequence = UDINT#4294967295 THEN
    CanTxExpectedSequence := UDINT#1;
ELSE
    CanTxExpectedSequence := CanTxResultSequence + UDINT#1;
END_IF;

IF (CanTxAcceptedSequence = CanTxResultSequence)
    AND (CanTxSubmitSequence = CanTxExpectedSequence) THEN
    CanTxRequest := CanTxFrame;
    IF CanTxFault OR NOT CanRxReady THEN
        CanTxResult := USINT#3;
        CanTxAcceptedSequence := CanTxExpectedSequence;
        CanTxResultSequence := CanTxExpectedSequence;
    ELSIF (CanTxRequest.iDLC < 0) OR (CanTxRequest.iDLC > 8)
        OR (CanTxRequest.diID < DINT#0)
        OR (CanTxRequest.diID > DINT#536870911)
        OR (NOT CanTxRequest.xFrameFormat AND (CanTxRequest.diID > DINT#2047)) THEN
        CanTxResult := USINT#2;
        CanTxAcceptedSequence := CanTxExpectedSequence;
        CanTxResultSequence := CanTxExpectedSequence;
    ELSIF CanTxReady THEN
        FOR CanByte := 1 TO 8 DO
            IF CanTxRequest.xFrameType OR (CanByte > CanTxRequest.iDLC) THEN
                CanTxRequest.arrData[CanByte] := BYTE#0;
            END_IF;
        END_FOR;
        CanTxRequest.udiSequence := UDINT#0;
        CanTxRequest.xUsed := TRUE;
        CanTxCounterBefore := CanComm.udiMessagesSend;
        CanData.arrMessagesSend[0] := CanTxRequest;
        CanTxAcceptedSequence := CanTxExpectedSequence;
    END_IF;
END_IF;

(* Receive mode 2 reserves a slot for every frame, including repeated IDs. *)
CanInputCopy := CanInputPD;
CanComm(
    xActivate := TRUE,
    xReceive := CanComm.xActive,
    xReceiveMode := FALSE,
    xSend := CanComm.xActive AND NOT CanTxFault,
    tBusTimeout := T#500ms,
    arrInputPD := CanInputCopy,
    arrOutputPD := CanOutputPD,
    udtCanData := CanData
);

CanRxReady := CanComm.xActive AND NOT CanComm.xError
              AND (CanComm.wDiagCode = WORD#16#8000)
              AND NOT CanComm.xCC_BusOff;
CanRxDiag := CanComm.wDiagCode;
CanRxAddDiag := CanComm.wAddDiagCode;
CanRxBusOff := CanComm.xCC_BusOff;
CanRxOverrunNow := CanComm.xCAIN_OVR OR CanComm.xCC_OVR
                   OR (CanComm.wDiagCode = WORD#16#C420);
IF CanRxOverrunNow AND NOT CanRxOverrunPrevious THEN
    CanRxOverrunEvents := CanRxOverrunEvents + UDINT#1;
END_IF;
CanRxOverrunPrevious := CanRxOverrunNow;
CanRxOverrun := CanRxOverrun OR CanRxOverrunNow;
CanRxModulePending := CanComm.usiReceiveBufferCount;
IF CanRxModulePending > CanRxModuleHighWater THEN
    CanRxModuleHighWater := CanRxModulePending;
END_IF;
CanRxTxCount := CanComm.udiMessagesSend;
CanTxModulePending := CanComm.usiSendBufferCount;

IF CanTxAcceptedSequence <> CanTxResultSequence THEN
    IF CanComm.udiMessagesSend <> CanTxCounterBefore THEN
        (* The function block confirms transfer to the module's TX FIFO. *)
        CanTxResult := USINT#1;
        CanTxResultSequence := CanTxAcceptedSequence;
    ELSIF NOT CanComm.xActive OR CanComm.xCC_BusOff
        OR (CanComm.wDiagCode = WORD#16#C414) OR CanTxTimer.Q THEN
        (* Delivery is uncertain. Block further TX and never replay this slot. *)
        CanData.arrMessagesSend[0].xUsed := FALSE;
        CanTxFault := TRUE;
        CanTxResult := USINT#4;
        CanTxResultSequence := CanTxAcceptedSequence;
    END_IF;
END_IF;
CanTxReady := CanRxReady AND NOT CanTxFault AND NOT CanTxTimer.Q
              AND (CanTxAcceptedSequence = CanTxResultSequence)
              AND NOT CanData.arrMessagesSend[0].xUsed
              AND (CanTxModulePending < USINT#60);

FOR CanSlot := 0 TO 199 DO
    IF CanData.arrMessagesReceive[CanSlot].xUsed THEN
        CanRxFrame := CanData.arrMessagesReceive[CanSlot];
        CanData.arrMessagesReceive[CanSlot].xUsed := FALSE;

        IF (CanRxFrame.iDLC >= 0) AND (CanRxFrame.iDLC <= 8) THEN
            FOR CanByte := 1 TO 8 DO
                IF CanRxFrame.xFrameType OR (CanByte > CanRxFrame.iDLC) THEN
                    CanRxFrame.arrData[CanByte] := BYTE#0;
                END_IF;
            END_FOR;

            IF CanRxCount = UDINT#4294967295 THEN
                CanRxFrame.udiSequence := UDINT#1;
            ELSE
                CanRxFrame.udiSequence := CanRxCount + UDINT#1;
            END_IF;

            CanRxHistory[CanRxNext] := CanRxFrame;
            CanRxLast := CanRxFrame;
            CanRxLastIndex := CanRxNext;
            IF CanRxNext = 199 THEN
                CanRxNext := 0;
            ELSE
                CanRxNext := CanRxNext + 1;
            END_IF;
            CanRxCount := CanRxFrame.udiSequence;
        ELSE
            CanRxInvalid := TRUE;
        END_IF;
    END_IF;
END_FOR;

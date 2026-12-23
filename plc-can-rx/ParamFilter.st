(* Mega Power only. Upper word changes on each lease renewal, lower
   word = PN module node * 256 + BCMU address. Zero releases the lease.
   Never reset the module parameters or clear either CAN FIFO. *)
FilterLease(IN := (CanFilterRequest <> UDINT#0) AND (FilterPrevious = CanFilterRequest),
            PT := T#15s);
FilterPrevious := CanFilterRequest;
FilterRequestedKey := CanFilterRequest MOD UDINT#65536;
FilterTimeout(IN := (CanFilterState = USINT#1) OR (CanFilterState = USINT#4), PT := T#5s);
FilterBackoff(IN := CanFilterState = USINT#5, PT := T#1s);
IF CanFilterRequest = UDINT#0 THEN
    FilterRejected := FALSE;
END_IF;

CASE CanFilterState OF
    0: (* Normal reception. Freeze both the slot and the target for this job. *)
        IF (CanFilterRequest >= UDINT#65536) AND NOT FilterRejected AND NOT FilterLease.Q
            AND CanRxReady AND NOT CanBatchBusy AND NOT CanRxHistoryMuted THEN
            FilterCluster := FilterRequestedKey MOD UDINT#128;
            FilterNode := UDINT_TO_DWORD(FilterRequestedKey / UDINT#256);
            IF ((FilterNode = DWORD#14) OR (FilterNode = DWORD#34) OR (FilterNode = DWORD#54) OR (FilterNode = DWORD#74))
               AND (((FilterCluster >= UDINT#80) AND (FilterCluster <= UDINT#88))
                    OR (FilterRequestedKey MOD UDINT#256 = UDINT#64)
                    OR (FilterRequestedKey MOD UDINT#256 = UDINT#128)) THEN
                IF FilterRequestedKey MOD UDINT#256 = UDINT#64 THEN
                    (* Bootloader E0 to E6. Device replies on site use priority
                       byte 00, while transmitted requests use 09. *)
                    FilterRanges[0].udiFrom := UDINT#16#00E00000;
                    FilterRanges[0].udiTo := UDINT#16#00E6FFFF;
                    FilterRanges[1].udiFrom := UDINT#16#01E00000;
                    FilterRanges[1].udiTo := UDINT#16#01E6FFFF;
                    FilterRanges[2].udiFrom := UDINT#16#08E00000;
                    FilterRanges[2].udiTo := UDINT#16#08E6FFFF;
                    FilterRanges[3].udiFrom := UDINT#16#09E00000;
                    FilterRanges[3].udiTo := UDINT#16#09E6FFFF;
                    FOR FilterIndex := 4 TO 29 DO
                        FilterRanges[FilterIndex].udiFrom := UDINT#0;
                        FilterRanges[FilterIndex].udiTo := UDINT#0;
                    END_FOR;
                ELSIF (FilterRequestedKey MOD UDINT#256) >= UDINT#128 THEN
                    (* OVERVIEW_FILTER *)
                ELSE
                (* Match AUP, UPD and ARQ just like params.py. Bit 24 may vary.
                   Allow both host and broadcast replies, indices 0B through 0E. *)
                FOR FilterIndex := 0 TO 5 DO
                    CASE FilterIndex OF
                        0, 1: FilterBase := UDINT#16#06000000;
                        2, 3: FilterBase := UDINT#16#0C000000;
                        4, 5: FilterBase := UDINT#16#12000000;
                    END_CASE;
                    FilterBase := FilterBase + FilterCluster * UDINT#65536;
                    IF (FilterIndex MOD 2) = 1 THEN
                        FilterBase := FilterBase + UDINT#16#01000000;
                    END_IF;
                    FilterRanges[FilterIndex * 2].udiFrom := FilterBase + UDINT#16#C80B;
                    FilterRanges[FilterIndex * 2].udiTo := FilterBase + UDINT#16#C80E;
                    FilterRanges[FilterIndex * 2 + 1].udiFrom := FilterBase + UDINT#16#FF0B;
                    FilterRanges[FilterIndex * 2 + 1].udiTo := FilterBase + UDINT#16#FF0E;
                END_FOR;
                FOR FilterIndex := 12 TO 29 DO
                    FilterRanges[FilterIndex].udiFrom := UDINT#0;
                    FilterRanges[FilterIndex].udiTo := UDINT#0;
                END_FOR;
                END_IF;
                CanFilterKey := FilterRequestedKey;
                CanFilterDiag := WORD#0;
                CanFilterPnRead := DWORD#0;
                CanFilterPnWrite := DWORD#0;
                FilterMode := BYTE#2;
                FilterRetry := 0;
                CanFilterState := USINT#1;
            END_IF;
        END_IF;
    2: (* Keep the filter only while this specific host request is live. *)
        IF FilterLease.Q OR (FilterRequestedKey <> CanFilterKey) OR CanRxHistoryMuted
           OR NOT CanRxReady THEN
            FilterRejected := CanFilterRequest <> UDINT#0;
            CanFilterState := USINT#3;
        END_IF;
    3: (* One complete deactivation before a new rising edge. *)
        IF NOT FilterFb.xActive AND NOT FilterBusy THEN
            FilterMode := BYTE#0;
            CanFilterState := USINT#4;
        END_IF;
    5: (* Retry only restoring receive-all, never replay a BCMU command. *)
        IF FilterBackoff.Q THEN
            CanFilterState := USINT#3;
        END_IF;
    6: (* Restoration failed. A fresh nonzero request cannot arm a new job. *)
        IF (CanFilterRequest <> UDINT#0) AND NOT FilterRejected THEN
            FilterRejected := TRUE;
            FilterRetry := 0;
            CanFilterState := USINT#3;
        END_IF;
END_CASE;

FilterReset := (CanFilterState = USINT#3) OR (CanFilterState = USINT#5);
FilterPn(dwNodeID := FilterNode, udtAsynCom := FilterCom, xBusy := FilterBusy);
FilterFb(xActivate := (CanFilterState = USINT#1) OR (CanFilterState = USINT#4),
         xReset := FilterReset, xResetParam := FALSE, bFilter29BitMode := FilterMode,
         arrFilter29BitRanges := FilterRanges, udtAsynCom := FilterCom);
IF (CanFilterState = USINT#1) OR (CanFilterState = USINT#4) THEN
    IF FilterFb.xError OR FilterTimeout.Q THEN
        CanFilterDiag := FilterFb.wDiagCode;
        CanFilterPnRead := FilterPn.dwDiagCodeRead;
        CanFilterPnWrite := FilterPn.dwDiagCodeWrite;
        FilterRejected := CanFilterRequest <> UDINT#0;
        IF CanFilterState = USINT#1 THEN
            CanFilterState := USINT#3;
        ELSIF FilterRetry < 2 THEN
            FilterRetry := FilterRetry + 1;
            CanFilterState := USINT#5;
        ELSE
            CanFilterState := USINT#6;
        END_IF;
    ELSIF FilterFb.xDone AND (FilterFb.wDiagCode = WORD#16#8000) THEN
        IF CanFilterState = USINT#1 THEN
            CanFilterState := USINT#2;
        ELSE
            CanFilterState := USINT#0;
            CanFilterKey := UDINT#0;
        END_IF;
    END_IF;
END_IF;

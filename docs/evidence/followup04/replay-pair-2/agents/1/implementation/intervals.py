def merge_intervals(intervals):
    """Merge overlapping or touching closed intervals.
    
    Args:
        intervals: List of (start, end) tuples where start <= end
        
    Returns:
        Sorted list of merged tuples
        
    Raises:
        ValueError: If any interval has start > end
    """
    # Validate all intervals have start <= end
    for i, (start, end) in enumerate(intervals):
        if start > end:
            raise ValueError(f"Interval {i} has start ({start}) > end ({end})")
    
    # Create a copy and sort by start, then by end
    sorted_intervals = sorted(intervals, key=lambda x: (x[0], x[1]))
    
    if not sorted_intervals:
        return []
    
    merged = [list(sorted_intervals[0])]
    
    for start, end in sorted_intervals[1:]:
        last_start, last_end = merged[-1]
        # Merge if overlapping or touching (start <= last_end)
        if start <= last_end:
            merged[-1][1] = max(last_end, end)
        else:
            merged.append([start, end])
    
    return [tuple(interval) for interval in merged]

import React from "react";

const statusNames = {ongoing: "更新中", completed: "已完结", unknown: "待确认"};

export function RegistrationStatus({ resource, details = false }) {
  const lifecycle = resource?.lifecycle;
  const status = lifecycle?.status || resource?.analysis?.series_status;
  return <div className="registration-work-status">
    <span className={`status ${status === "completed" ? "good" : ""}`}>{statusNames[status] || "待确认"}</span>
    {lifecycle?.ready_to_delete
      ? <small className="registration-finished">已存齐，可删除登记</small>
      : (details || status === "completed") && lifecycle?.message ? <small>{lifecycle.message}</small> : null}
  </div>;
}

package com.mycompany.canloader;

public class ParamRow{
	//升级设备类型
	private String type;
	//发送段号后的休眠时间
	private int sendPartSleepTime;
	//发送广播查询后的休眠时间
	private int sendBroadcastSleepTime;
	//发送广播查询后的休眠时间2
	private int sendBroadcastSleepTime2;
	//检测设备状态后的休眠时间
	private int checkDeviceStateSleepTime;
	//发送升级数据后的休眠时间
	private int sendUpdateDataSleepTime;
	//发送CRC校验后的休眠时间
	private int sendCrcSleepTime;
	//检测这一段传输结果后的休眠时间
	private int checkPartSleepTime;
        public ParamRow() {
            
        this.type = "默认类型"; // 可以根据实际需求修改
        this.sendPartSleepTime = 20;           // 发送段号后的休眠时间（毫秒）
        this.sendBroadcastSleepTime = 20;      // 第一次广播查询后的休眠时间
        this.sendBroadcastSleepTime2 = 100;     // 第二次广播查询后的休眠时间
        this.checkDeviceStateSleepTime = 2;   // 检测设备是否接收到段号后的延时
        this.sendUpdateDataSleepTime = 3;      // 每次发送升级数据之间的延时
        this.sendCrcSleepTime = 5;            // 发送 CRC 校验之后的延时
        this.checkPartSleepTime = 30;         // 检查一段传输状态的间隔时间
}
	public String getType() {
		return type;
	}
	public void setType(String type) {
		this.type = type;
	}
	public int getSendPartSleepTime() {
		return sendPartSleepTime;
	}
	public void setSendPartSleepTime(int sendPartSleepTime) {
		this.sendPartSleepTime = sendPartSleepTime;
	}
	public int getSendBroadcastSleepTime() {
		return sendBroadcastSleepTime;
	}
	public void setSendBroadcastSleepTime(int sendBroadcastSleepTime) {
		this.sendBroadcastSleepTime = sendBroadcastSleepTime;
	}
	public int getSendBroadcastSleepTime2() {
		return sendBroadcastSleepTime2;
	}
	public void setSendBroadcastSleepTime2(int sendBroadcastSleepTime2) {
		this.sendBroadcastSleepTime2 = sendBroadcastSleepTime2;
	}
	public int getCheckDeviceStateSleepTime() {
		return checkDeviceStateSleepTime;
	}
	public void setCheckDeviceStateSleepTime(int checkDeviceStateSleepTime) {
		this.checkDeviceStateSleepTime = checkDeviceStateSleepTime;
	}
	public int getSendUpdateDataSleepTime() {
		return sendUpdateDataSleepTime;
	}
	public void setSendUpdateDataSleepTime(int sendUpdateDataSleepTime) {
		this.sendUpdateDataSleepTime = sendUpdateDataSleepTime;
	}
	public int getSendCrcSleepTime() {
		return sendCrcSleepTime;
	}
	public void setSendCrcSleepTime(int sendCrcSleepTime) {
		this.sendCrcSleepTime = sendCrcSleepTime;
	}
	public int getCheckPartSleepTime() {
		return checkPartSleepTime;
	}
	public void setCheckPartSleepTime(int checkPartSleepTime) {
		this.checkPartSleepTime = checkPartSleepTime;
	}
}

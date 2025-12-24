package com.mycompany.canloader;

//更新程序过程
public class UserLoadFlash extends Thread
{
	public UserLoadFlash()
	{
		;
	}
	
	//需要更新的网络号及结点号
	public static int LoadNet = 0;
	public static int LoadEcu = 0;
	public static int sleepTime = 1000;
	public static int PCWorkState = 0;			//PC机正在工作状态,0:未烧录 1:正在烧录 2:暂停烧录 3:保持Boot
	
	public static void UpdataLoadNet(int net ,int ecu){
		if(PCWorkState == 1){
			return;
		}
		
		LoadNet = net;
		LoadEcu = ecu;
	}
	
	public void run()
	{
		while(isRun)
		{
			if(PCWorkState == 0)	//空闲时查询设备信息
			{
				UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff);
			}
			else if(PCWorkState == 3)	//保持Boot
			{
				if(LoadNet==0 && LoadEcu==0)
					UserCanMsgApi.Can_StayInBootCmd(0xff, 0xff);
				else
					UserCanMsgApi.Can_StayInBootCmd(LoadNet, LoadEcu);
			}
			
			try {
				sleep(sleepTime);
			}catch (InterruptedException e) {
				e.printStackTrace();
			}
		}
	}
	private boolean isRun=true;
	public void stopThread() {
		isRun =false;
	}
	
}

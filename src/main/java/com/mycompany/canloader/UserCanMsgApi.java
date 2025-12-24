package com.mycompany.canloader;

//import user.CanDriver.CanTaskThread;

public class UserCanMsgApi implements UserConfig
{
	public UserCanMsgApi()
	{
		;
	}
	
	/*
	 * 广播查询报文
	 */

	public static int Can_SearchDeviceCmd(int net,int ecu)
	{
		byte[] data = new byte[8];	//数据域
		int CanId = ecu | (net<< 8) |(e_SEARCHSTATE_MSG << 16) |(1<<27)|(1<<24);//帧ID
		int result = 0;
		
		for(int i = 0;i < 8;i++)
		{
			data[i] = 0;
		}
		
		result = CanTaskThread.CanSendMessage(CanId, (byte) 0x8, data);
		return result;
	}
	
	/*
	 *请求进入转发模式
	 */
	public static int Can_IntoTranSmitCmd(int net ,int ecu)
	{
		byte[] data = new byte[8];	//数据域
		int CanId = 0;				//帧ID
		int result = 0;
		
		CanId = ecu | (net << 8) |(e_HANDLE_MSG << 16)|(1 << 27)|(1<<24);
		data[0] = 1;			//上位机请求
		data[1] = e_INTTRANSMIT_CMD;
				
		result = CanTaskThread.CanSendMessage(CanId, (byte) 0x8, data);
		
		return result;
	}
	
	/*
	 *请求退出转发模式
	 */
	public static int Can_OutOfTranSmitCmd(int net ,int ecu)
	{
		byte[] data = new byte[8];	//数据域
		int CanId = 0;				//帧ID
		int result = 0;
		
		CanId = ecu | (net << 8) |(e_HANDLE_MSG << 16)|(1 << 27)|(1<<24);
		data[0] = 1;			//上位机请求
		data[1] = e_OUTTRANSMIT_CMD;
				
		result = CanTaskThread.CanSendMessage(CanId, (byte) 0x8, data);
		
		return result;
	}
	
	/*
	 *请求进入程序烧录
	 */
	public static int Can_IntoUpdataCmd(int net ,int ecu,int SectionNum)
	{
		byte[] data = new byte[8];	//数据域
		int CanId = 0;				//帧ID
		int result = 0;
		
		CanId = ecu | (net << 8) |(e_HANDLE_MSG << 16)|(1 << 27)|(1<<24);
		data[0] = 1;			//上位机请求
		data[1] = e_INTOLOAD_CMD;			//指令类型
		data[2] = 0;			//保留
		data[3] = (byte) (SectionNum & 0xff);
		data[4] = (byte) (SectionNum >> 8 & 0xff);
		
		
		result = CanTaskThread.CanSendMessage(CanId, (byte) 0x8, data);
		
		return result;
	}
	
	/*
	 *请求退出烧录模式
	 */
	public static int Can_OutOfUpdataCmd(int net ,int ecu)
	{
		byte[] data = new byte[8];	//数据域
		int CanId = 0;				//帧ID
		int result = 0;
		
		CanId = ecu | (net << 8) |(e_HANDLE_MSG << 16)|(1 << 27)|(1<<24);
		data[0] = 1;			//上位机请求
		data[1] = e_OUTLOAD_CMD;
				
		result = CanTaskThread.CanSendMessage(CanId, (byte) 0x8, data);
		
		return result;
	}
	/*
	 * 复位设备命令
	 */
	public static int Can_ResetCmd(int net ,int ecu)
	{
		byte[] data = new byte[8];	//数据域
		int CanId = 0;				//帧ID
		int result = 0;
		
		CanId = 0xff | (0xff << 8) |(e_HANDLE_MSG << 16)|(1 << 27)|(1<<24);
		data[0] = 1;			//上位机请求
		data[1] = e_REQRESET_CMD;
				
		result = CanTaskThread.CanSendMessage(CanId, (byte)0x8, data);
		
		return result;
	}
	
	/*
	 *重新设备网络号结点号命令
	 */
	public static int Can_SetIdCmd(int SNet ,int SEcu,int DNet,int DEcu)
	{
		byte[] data = new byte[8];	//数据域
		int CanId = 0;				//帧ID
		int result = 0;
		
		CanId = (SEcu & 0xff) | (SNet << 8) |(e_HANDLE_MSG << 16)|(1 << 27)|(1<<24);
		data[0] = 1;			//上位机请求
		data[1] = e_RESETNET_CMD;
		data[2] = 0;
		
		data[3] = (byte) (DNet & 0xff);
		data[4] = (byte) (DEcu & 0xff);
		System.out.println(Integer.toHexString(CanId));
		for(int i = 0;i < 8;i++)
		{
			System.out.print("Data:"+data[i]+ " ");
		}
		System.out.println();
				
		result = CanTaskThread.CanSendMessage(CanId, (byte)0x8, data);
		
		return result;
	}
	
	/*
	 * 发送段信息
	 */
	public static int Can_SendSectionMsg(int net,int ecu,int StartAddress,int len,int CRC)
	{
		int Id = 0;
		byte[] data = new byte[8];
		int result = 0;
		
		if(Id < 0 || Id > 0x1fffffff)
		{
			return(-1);
		}
		
		Id = ecu |(net << 8)|(e_STARTLOAD_MSG << 16)|(1<<24)|(1 << 27);
		
		//起始地址
		data[0] = (byte) (StartAddress & 0xff);
		data[1] = (byte) (StartAddress >> 8 & 0xff);
		data[2] = (byte) (StartAddress >> 16 & 0xff);
		data[3] = (byte) (StartAddress >> 24 & 0xff);
		
		data[4] = (byte) (len & 0xff);
		data[5] = (byte) (len >> 8 & 0xff);
		
		data[6] = (byte) (CRC & 0xff);
		data[7] = (byte) (CRC >> 8 & 0xff);
		
		result = CanTaskThread.CanSendMessage(Id, (byte)0x8, data);
		
		return result;
			
	}
	
	/*
	 * 发送段中的数据
	 */
	public static int Can_SendSectionData(int net ,int ecu,int len,int index,byte[] flashData)
	{
		int Id = 0;
		byte[] data = new byte[8];
		int result = 0;
		
//		if(Id < 0 || Id > 0x1fffffff)
//		{
//			return(-1);
//		}
		
		Id = ecu |(net << 8)|(e_LOADDATA_MSG << 16)|(1<<24)|(1 << 27);
		
		//起始地址
		data[0] = (byte) (index & 0xff);
		data[1] = (byte) ((len << 4 & 0xf0)|(index >> 8 &0x0f));
		
		for(int i = 0;i < len;i++)
		{
			data[2+i] = flashData[i+index];
		}
		
		result = CanTaskThread.CanSendMessage(Id, (byte)0x8, data);
		
		return result;
	}
	
	/*
	 * 发送段信息(重新发送)
	 */
	public int Can_ReSendSectionMsg(int net,int ecu,int StartAddress,int len,int CRC)
	{
		int Id = 0;
		byte[] data = new byte[8];
		int result = 0;
		
		if(Id < 0 || Id > 0x1fffffff)
		{
			return(-1);
		}
		
		Id = ecu |(net << 8)|(0xE3 << 16)|(1<<24)|(1 << 27);
		
		//起始地址
		data[0] = (byte) (StartAddress & 0xff);
		data[1] = (byte) (StartAddress >> 8 & 0xff);
		data[2] = (byte) (StartAddress >> 16 & 0xff);
		data[3] = (byte) (StartAddress >> 24 & 0xff);
		
		data[4] = (byte) (len & 0xff);
		data[5] = (byte) (len >> 8 & 0xff);
		
		data[6] = (byte) (CRC & 0xff);
		data[7] = (byte) (CRC >> 8 & 0xff);
		
		result = CanTaskThread.CanSendMessage(Id, (byte)0x8, data);
		
		return result;
			
	}
	
	/*
	 * 发送段的校验信息
	 */

	public static int Can_SendCRCMsg(int net,int ecu,int Over,int CRC)
	{
		int Id = 0;
		byte[] data = new byte[8];
		int result = 0;
		
		if(Id < 0 || Id > 0x1fffffff)
		{
			return(-1);
		}
		
		Id = ecu |(net << 8)|(e_STARTCRC_MSG << 16)|(1<<24)|(1 << 27);
		
		//起始地址
		data[0] = (byte) (Over & 0xff);		
		data[1] = (byte) (CRC & 0xff);
		data[2] = (byte) (CRC >> 8 & 0xff);
		
		result = CanTaskThread.CanSendMessage(Id, (byte)0x8, data);
		
		return result;			
	}
	
	
	/*
	 *请求进入Stay In Boot模式
	 */
	public static int Can_StayInBootCmd(int net ,int ecu)
	{
		byte[] data = new byte[8];	//数据域
		int CanId = ecu | (net<< 8) |(e_STAYINBOOT_CMD << 16) |(1<<27)|(1<<24);//帧ID
		int result = 0;
		
		for(int i = 0;i < 8;i++){
			data[i] = 0;
		}
		result = CanTaskThread.CanSendMessage(CanId, (byte)0x8, data);
		return result;
	}
}

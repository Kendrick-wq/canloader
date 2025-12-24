package com.mycompany.UDPClient;

import com.mycompany.canloader.Log;
import java.io.IOException;
import java.io.OutputStream;
import java.util.Arrays;

import com.mycompany.canloader.UserConfig;
import com.mycompany.canloader.UserLoadFlash;

public class udpUpdateCmd implements UserConfig
{
    public OutputStream user;

    public udpUpdateCmd(OutputStream user)
    {
        this.user = user;
    }

    public int ProSoftCmdMsg(int eInttransmitCmd)
    {
        if(user == null)
        {
            return (-2);
        }

        byte[] data = new byte[19];

        data[0] = 0;
        data[1] = 0;

        data[2] = 0x13;
        data[3] = 0x24;

        data[4] = 0;
        data[5] = 0x0d;

//		data[6] = 0x6e;
        data[6] = (byte)UserLoadFlash.LoadEcu;

        data[7] = 0x10;

        data[8] = 0x00;
        data[9] = 0x1e;

        data[10] = 0x00;
        data[11] = 0x03;

        data[12] = 0x06;

        data[13] = 0x4e;
        data[14] = (byte) 0xee;

        data[15] = 0x24;
        data[16] = 0x10;

        if(e_REQRESET_CMD == eInttransmitCmd)
        {
            data[17] = 0x4e;
            data[18] = (byte) 0xee;
        }
        else if(eInttransmitCmd == e_INTTRANSMIT_CMD)
        {		
            data[17] = 0x24;
            data[18] = 0x10;
        }
        else
        {
            return(-3);
        }

        try 
        {
            //System.out.println(Arrays.toString(data));
            user.write(data, 0, 19);
        } 
        catch (IOException e) 
        {
            // TODO Auto-generated catch block
            e.printStackTrace();
            return(-1);
        }

        return (0);
    }


    /*发送命令字符*/
    public int SendCmdMessage(int eInttransmitCmd)
    {
        if(user == null)
        {
            return (-2);
        }

        byte[] data = new byte[15];		

        /*事务单元标识符*/
        data[0] = 0;
        data[1] = 0;

        /*协议标识符*/
        data[2] = 0x13;
        data[3] = 0x24;

        /*后续字节长度*/
        data[4] = 0;
        data[5] = 9;

        /*单元标识符*/
//		data[6] = 0;
        data[6] = (byte) UserLoadFlash.LoadEcu;

        /*功能码*/
        data[7] = (byte) 0x10;

        /*起始地址*/
        data[8] = 0;
        data[9] = 33;

        /*寄存器个数*/
        data[10] = 0;
        data[11] = 1;

        /*Byte长度*/
        data[12] = 2;

        /*数据域*/
        data[13] = 0;
        data[14] = (byte) (eInttransmitCmd & 0xff);


        try 
        {
            user.write(data,0,15);
        } 
        catch (IOException e) 
        {
            // TODO Auto-generated catch block
            e.printStackTrace();
            return(-1);
        }

        return(0);
    }


    /*发送命令字符*/
    public int SendSectionMsg(int StartAddr,int length,int CRC)
    {
        if(user == null)
        {
                return (-2);
        }

        byte[] data = new byte[21];		

        /*事务单元标识符*/
        data[0] = 0;
        data[1] = 0;

        /*协议标识符*/
        data[2] = 0x13;
        data[3] = 0x24;

        /*后续字节长度*/
        data[4] = 0;
        data[5] = 15;

        /*单元标识符*/
//		data[6] = 0;
        data[6] = (byte)UserLoadFlash.LoadEcu;

        /*功能码*/
        data[7] = (byte) 0x10;

        /*起始地址为1000*/
        data[8] = 0x03;
        data[9] = (byte) 0xE8;

        /*寄存器个数*/

        data[10] = 0;
        data[11] = 4;

        /*Byte Count*/	
        data[12] = 8;

        /*起始地址*/
        data[13] = (byte) (StartAddr >> 24 & 0xff);
        data[14] = (byte) (StartAddr >> 16 & 0xff);
        data[15] = (byte) (StartAddr >> 8 & 0xff);
        data[16] = (byte) (StartAddr & 0xff);

        /*段长度*/
        data[17] = (byte) (length >> 8 & 0xff);
        data[18] = (byte) (length & 0xff);

        /*CRC*/
        data[19] = (byte) (CRC >> 8 & 0xff);
        data[20] = (byte) (CRC & 0xff);

        try 
        {
            //System.out.println("发送命令字符" + Arrays.toString(data));
            user.write(data,0,21);
        } 
        catch (IOException e) 
        {
            // TODO Auto-generated catch block
            e.printStackTrace();
            return(-1);
        }

        return(0);
    }

    /*发送更新段报文*/
    public int SendflashMsg(int dataindex,int length,byte[] flashdata)
    {
        if(user == null)
        {
            return (-2);
        }

        byte[] data = new byte[17 + length];				
        int datalength = length + 11;

        /*事务单元标识符*/
        data[0] = 0;
        data[1] = 0;

        /*协议标识符*/
        data[2] = 0x13;
        data[3] = 0x24;

        /*后续字节长度*/
        data[4] = (byte) (datalength >> 16 & 0xff);
        data[5] = (byte) (datalength & 0xff);

        /*单元标识符*/
        data[6] = (byte)UserLoadFlash.LoadEcu;

        /*功能码*/
        data[7] = (byte) 0x10;

        /*起始地址*/
        data[8] = 0x03;
        data[9] = (byte) 0xEC;

        //序号
        /*寄存器个数*/
        int regedistNum = length/2 + 2;

        data[10] = (byte) (regedistNum >> 8 & 0xff);
        data[11] = (byte) (regedistNum & 0xff);

        /*Byte Count*/
        int ByteCount = length + 4;
        data[12] = (byte) (ByteCount & 0xff);

        /*数据域*/
        data[13] = (byte) (dataindex >> 8 & 0xff);
        data[14] = (byte) (dataindex & 0xff);

        //长度
        data[15] = (byte) (length >> 8 & 0xff);
        data[16] = (byte) (length & 0xff);

        for(int i = 0;i < length;i++)
        {
            data[17+i] = flashdata[i+dataindex];
        }

        try 
        {
            //System.out.println("更新段报文：" + Arrays.toString(data));
            user.write(data,0,17 + length);
        } 
        catch (IOException e) 
        {
            Log.getInstance().error("TCP SendMessage:发送失败!");
            // TODO Auto-generated catch block
            e.printStackTrace();
            return(-1);
        }

        return(0);
    }

    /*发送请求查询状态报文*/

    public int SendBoardMessage()
    {
        if(user == null)
        {
            return (-2);
        }

        byte[] data = new byte[12];		

        /*事务单元标识符*/
        data[0] = 0;
        data[1] = 37;

        /*协议标识符*/
        data[2] = 0x13;
        data[3] = 0x24;

        /*后续字节长度*/
        data[4] = 0;
        data[5] = 6;

        /*单元标识符*/
//		data[6] = 0;
        data[6] = (byte)UserLoadFlash.LoadEcu;

        /*功能码*/
        data[7] = 0x03;

        /*寄存器地址*/
        data[8] = 0x00;
        data[9] = 37;
        /*寄存器个数*/
        data[10] = 0x00;
        data[11] = 0x6;

        try 
        {
            user.write(data,0,12);
        } 
        catch (IOException e) 
        {
            // TODO Auto-generated catch block
            e.printStackTrace();
            return(-1);
        }

        return(0);
    }

    /*发送请求查询状态报文*/

    public int SendBoardMessageAll()
    {
        if(user == null)
        {
            return (-2);
        }

        byte[] data = new byte[12];		

        /*事务单元标识符*/
        data[0] = 0;
        data[1] = 37;

        /*协议标识符*/
        data[2] = 0x13;
        data[3] = 0x24;

        /*后续字节长度*/
        data[4] = 0;
        data[5] = 6;

        /*单元标识符*/
        data[6] = 0;

        /*功能码*/
        data[7] = 0x03;

        /*寄存器地址*/
        data[8] = 0x00;
        data[9] = 37;
        /*寄存器个数*/
        data[10] = 0x00;
        data[11] = 0x6;

        try 
        {
            user.write(data,0,12);
        } 
        catch (IOException e) 
        {
            // TODO Auto-generated catch block
            e.printStackTrace();
            return(-1);
        }

        return(0);
    }

    /*
     * 发送烧录完成标志报文
     */
    public int SendUpdataComplete(int flag)
    {
        if(user == null)
        {
            return (-2);
        }

        byte[] data = new byte[15];		

        /*事务单元标识符*/
        data[0] = 0;
        data[1] = 0;

        /*协议标识符*/
        data[2] = 0x13;
        data[3] = 0x24;

        /*后续字节长度*/
        data[4] = 0;
        data[5] = 9;

        /*单元标识符*/
//		data[6] = 0;
        data[6] = (byte)UserLoadFlash.LoadEcu;

        /*功能码*/
        data[7] = (byte) 0x10;

        /*起始地址*/
        data[8] = 0;
        data[9] = 36;

        /*寄存器个数*/
        data[10] = 0;
        data[11] = 1;

        /*Byte Count*/
        data[12] = 2;

        /*寄存器值*/
        data[13] = 0;
        data[14] = (byte) (flag & 0xff);

        try 
        {
            user.write(data,0,15);
        } 
        catch (IOException e) 
        {
            // TODO Auto-generated catch block
            e.printStackTrace();
            return(-1);
        }

        return(0);
    }
}
